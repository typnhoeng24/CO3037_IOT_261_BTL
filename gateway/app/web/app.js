(() => {
  let state = null;
  let ws = null;
  let reconnectTimer = null;
  let draggingSliderKey = null;
  const draftDuty = {}; // key: `${node_id}:${tid}` -> slider draft while dragging

  window.addEventListener("pointerup", () => { draggingSliderKey = null; });
  window.addEventListener("pointercancel", () => { draggingSliderKey = null; });

  const RESULT_LABELS = {
    applied: { text: "Đã áp dụng", cls: "badge-ok" },
    invalid: { text: "Lệnh lỗi", cls: "badge-err" },
    timeout: { text: "Hết thời gian", cls: "badge-err" },
    superseded: { text: "Đã thay thế", cls: "badge-muted" },
    rejected: { text: "Từ chối", cls: "badge-warn" },
  };

  function toast(msg, kind = "ok") {
    const box = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  function fmtTime(ms) {
    if (!ms) return "--";
    return new Date(ms).toLocaleTimeString("vi-VN", { hour12: false });
  }

  function fmtUptime(s) {
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    if (h > 0) return `${h}h ${m}m ${sec}s`;
    if (m > 0) return `${m}m ${sec}s`;
    return `${sec}s`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  // --- Modal ---
  const backdrop = document.getElementById("modal-backdrop");
  const modalTitle = document.getElementById("modal-title");
  const modalForm = document.getElementById("modal-form");

  function openModal(title, html, onSubmit) {
    modalTitle.textContent = title;
    modalForm.innerHTML = html;
    backdrop.classList.remove("hidden");
    modalForm.onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(modalForm);
      try {
        await onSubmit(fd, modalForm);
        closeModal();
        await fetchState();
      } catch (err) {
        toast(err.message || "Có lỗi xảy ra", "err");
      }
    };
  }

  function closeModal() {
    backdrop.classList.add("hidden");
    modalForm.onsubmit = null;
  }

  document.getElementById("modal-close").onclick = closeModal;
  backdrop.onclick = (e) => { if (e.target === backdrop) closeModal(); };

  // --- Renderers ---
  function renderConnections(data) {
    const grid = document.getElementById("connections-grid");
    const m = data.mqtt_local;
    let html = `
      <div class="card">
        <div class="card-head">
          <div>
            <div class="card-title">MQTT Local (Mosquitto)</div>
            <div class="card-meta">Broker nội bộ cho ESP / Hub</div>
          </div>
          <span class="badge ${m.connected ? "badge-ok" : "badge-err"}">
            ${m.connected ? "Connected" : "Disconnected"}
          </span>
        </div>
        <div class="kv-list">
          <div class="kv"><span>Địa chỉ</span><strong>${esc(m.host)}:${m.port}</strong></div>
          <div class="kv"><span>Username</span><strong>${esc(m.username || "(anonymous)")}</strong></div>
          <div class="kv"><span>Mật khẩu</span><strong>${m.has_password ? "Đã cấu hình" : "Trống"}</strong></div>
        </div>
        <button class="btn btn-ghost btn-sm" data-edit-mqtt>Chỉnh sửa &amp; Kết nối lại</button>
      </div>
    `;

    for (const c of data.clouds) {
      let badgeCls = "badge-err";
      let badgeTxt = "Disconnected";
      if (!c.enabled) {
        badgeCls = "badge-muted";
        badgeTxt = "Disabled";
      } else if (!c.has_token) {
        badgeCls = "badge-warn";
        badgeTxt = "Chưa có token";
      } else if (c.connected) {
        badgeCls = "badge-ok";
        badgeTxt = "Connected";
      }

      const qCls = c.queue_size > 0 ? "pill pill-warn" : "pill";
      html += `
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">${esc(c.name)}</div>
              <div class="card-meta">${c.sync_config ? "Nguồn chuẩn (Shared Attributes)" : "Phản chiếu dữ liệu & RPC"}</div>
            </div>
            <span class="badge ${badgeCls}">${badgeTxt}</span>
          </div>
          <div class="kv-list">
            <div class="kv"><span>Server</span><strong>${esc(c.host)}:${c.port} ${c.tls ? "(TLS)" : ""}</strong></div>
            <div class="kv"><span>Token</span><strong>${esc(c.token_masked || "Chưa điền")}</strong></div>
            <div class="kv"><span>Hàng đợi đẩy bù</span><span class="${qCls}">${c.queue_size} bản ghi</span></div>
            <div class="kv"><span>Đồng bộ gần nhất</span><strong>${fmtTime(c.last_sync_ts)}</strong></div>
          </div>
          <button class="btn btn-ghost btn-sm" data-edit-cloud="${esc(c.name)}">Chỉnh sửa &amp; Kết nối lại</button>
        </div>
      `;
    }

    grid.innerHTML = html;

    const mqttBtn = grid.querySelector("[data-edit-mqtt]");
    if (mqttBtn) mqttBtn.onclick = () => openMqttModal(m);

    grid.querySelectorAll("[data-edit-cloud]").forEach((btn) => {
      const name = btn.getAttribute("data-edit-cloud");
      const cloud = data.clouds.find((x) => x.name === name);
      btn.onclick = () => openCloudModal(cloud);
    });
  }

  async function sendFanDuty(nid, target, value, triggerBtn = null) {
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      const res = await api(`/api/nodes/${encodeURIComponent(nid)}/command`, "POST", {
        target,
        value,
      });
      delete draftDuty[`${nid}:${target}`];
      const lbl = RESULT_LABELS[res.result]?.text || res.result;
      const appliedTxt = res.applied_value != null ? ` (thực tế ${res.applied_value}%)` : "";
      toast(
        `${nid} #${target} → ${value}%: ${lbl}${appliedTxt} [${res.latency_ms}ms]`,
        res.success ? "ok" : "err"
      );
      await fetchState();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  function renderNodes(data) {
    const grid = document.getElementById("nodes-grid");
    // Chỉ tạm hoãn re-render trong lúc tay đang giữ và kéo thanh trượt
    if (draggingSliderKey !== null) {
      return;
    }

    if (!data.nodes.length) {
      grid.innerHTML = `<div class="card empty">Chưa có node nào. Nhấn "+ Thêm Node" hoặc chạy fake_node.py.</div>`;
      return;
    }

    const targets = Object.entries(data.targets || { 1: "fan_duty" });
    const primaryTid = String(data.control?.primary_target ?? 1);
    let html = "";

    for (const n of data.nodes) {
      const temp = n.telemetry ? `${Number(n.telemetry.temperature).toFixed(1)} °C` : "--";
      const hum = n.telemetry ? `${Number(n.telemetry.humidity).toFixed(1)} %` : "--";
      const primaryState = n.states?.[primaryTid];
      const fanDisplay = primaryState != null
        ? `${Number(primaryState.value)} %`
        : (n.telemetry && n.telemetry.applied_value != null ? `${Number(n.telemetry.applied_value)} %` : "--");

      let nodeStateBadge = "";
      if (n.node_state === "failsafe") {
        nodeStateBadge = `<span class="badge badge-warn">FAILSAFE</span>`;
      } else if (n.node_state === "ok") {
        nodeStateBadge = `<span class="badge badge-ok">OK</span>`;
      }

      const targetControls = targets.map(([tid, tname]) => {
        const st = n.states?.[tid];
        const actual = st != null ? Number(st.value) : 0;
        const key = `${n.node_id}:${tid}`;
        const sliderVal = key in draftDuty ? draftDuty[key] : actual;
        const presets = [0, 50, 75, 100].map((p) => `
          <button type="button"
                  class="${actual === p ? "active" : ""}"
                  data-preset-node="${esc(n.node_id)}"
                  data-preset-target="${esc(tid)}"
                  data-preset-val="${p}">${p}%</button>
        `).join("");

        return `
          <div class="pwm-card">
            <div class="pwm-head">
              <span>#${esc(tid)} ${esc(tname)}</span>
              <span class="badge ${actual > 0 ? "badge-ok" : "badge-muted"}">Đang chạy: ${actual}%</span>
            </div>
            <div class="pwm-slider-row">
              <input type="range" min="0" max="100" step="5" value="${sliderVal}"
                     data-slider-node="${esc(n.node_id)}"
                     data-slider-target="${esc(tid)}" />
              <span class="pwm-val-label" data-slider-out="${esc(key)}">${sliderVal}%</span>
              <button type="button" class="btn btn-primary btn-sm"
                      data-send-node="${esc(n.node_id)}"
                      data-send-target="${esc(tid)}">Gửi</button>
            </div>
            <div class="pwm-presets">${presets}</div>
          </div>
        `;
      }).join("");

      const th = n.thresholds || {};
      const tOn = th.ctrl_t_on ?? "--";
      const tMax = th.ctrl_t_max ?? "--";
      const hyst = th.ctrl_hyst ?? "--";
      const tOff = (th.ctrl_t_on != null && th.ctrl_hyst != null)
        ? (Number(th.ctrl_t_on) - Number(th.ctrl_hyst)).toFixed(1)
        : "--";

      html += `
        <div class="card">
          <div class="card-head">
            <div>
              <div class="card-title">
                ${esc(n.node_id)}
                <span class="badge ${n.online ? "badge-ok" : "badge-err"}">${n.online ? "Online" : "Offline"}</span>
                ${nodeStateBadge}
              </div>
              <div class="card-meta">
                reading_id: ${n.last_reading_id ?? "--"} &bull; mất gói: ${n.lost_total} &bull; cập nhật: ${fmtTime(n.last_seen)}
              </div>
            </div>
            <div style="display:flex;gap:6px;">
              <button class="btn btn-ghost btn-sm" data-edit-node="${esc(n.node_id)}">Ngưỡng</button>
              <button class="btn btn-danger btn-sm" data-del-node="${esc(n.node_id)}">Xóa</button>
            </div>
          </div>

          <div class="telemetry-row">
            <div class="metric-box">
              <div class="metric-label">Nhiệt độ</div>
              <div class="metric-value">${temp}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">Độ ẩm</div>
              <div class="metric-value">${hum}</div>
            </div>
            <div class="metric-box">
              <div class="metric-label">Quạt PWM</div>
              <div class="metric-value">${fanDisplay}</div>
            </div>
          </div>

          <div class="control-block">
            <div class="control-row">
              <span class="card-meta">Chế độ điều khiển</span>
              <div class="mode-switch">
                <button class="${n.mode === "auto" ? "active" : ""}" data-mode-node="${esc(n.node_id)}" data-mode="auto">AUTO</button>
                <button class="${n.mode === "manual" ? "active" : ""}" data-mode-node="${esc(n.node_id)}" data-mode="manual">MANUAL</button>
              </div>
            </div>
            <div class="targets-list">${targetControls}</div>
            <div class="thresholds-bar">
              <span class="pill">Bật: ${tOn} °C</span>
              <span class="pill">Max 100%: ${tMax} °C</span>
              <span class="pill">Trễ tắt: ${hyst} °C (≤ ${tOff} °C)</span>
            </div>
          </div>
        </div>
      `;
    }

    grid.innerHTML = html;

    grid.querySelectorAll("[data-mode-node]").forEach((btn) => {
      btn.onclick = async () => {
        const nid = btn.getAttribute("data-mode-node");
        const mode = btn.getAttribute("data-mode");
        try {
          await api(`/api/nodes/${encodeURIComponent(nid)}/config`, "PUT", { mode });
          toast(`${nid}: đã chuyển sang ${mode.toUpperCase()}`);
          await fetchState();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });

    grid.querySelectorAll("[data-slider-node]").forEach((slider) => {
      const nid = slider.getAttribute("data-slider-node");
      const tid = slider.getAttribute("data-slider-target");
      const key = `${nid}:${tid}`;
      slider.onpointerdown = () => {
        draggingSliderKey = key;
      };
      slider.oninput = () => {
        const val = Number(slider.value);
        draftDuty[key] = val;
        const out = grid.querySelector(`[data-slider-out="${CSS.escape(key)}"]`);
        if (out) out.textContent = `${val}%`;
      };
      slider.onchange = () => {
        draggingSliderKey = null;
        const val = Number(slider.value);
        sendFanDuty(nid, Number(tid), val);
      };
    });

    grid.querySelectorAll("[data-send-node]").forEach((btn) => {
      btn.onclick = () => {
        const nid = btn.getAttribute("data-send-node");
        const tid = Number(btn.getAttribute("data-send-target"));
        const slider = grid.querySelector(
          `[data-slider-node="${CSS.escape(nid)}"][data-slider-target="${tid}"]`
        );
        const val = slider ? Number(slider.value) : 0;
        sendFanDuty(nid, tid, val, btn);
      };
    });

    grid.querySelectorAll("[data-preset-node]").forEach((btn) => {
      btn.onclick = () => {
        const nid = btn.getAttribute("data-preset-node");
        const tid = Number(btn.getAttribute("data-preset-target"));
        const val = Number(btn.getAttribute("data-preset-val"));
        sendFanDuty(nid, tid, val, btn);
      };
    });

    grid.querySelectorAll("[data-edit-node]").forEach((btn) => {
      const nid = btn.getAttribute("data-edit-node");
      const node = data.nodes.find((x) => x.node_id === nid);
      btn.onclick = () => openThresholdModal(node);
    });

    grid.querySelectorAll("[data-del-node]").forEach((btn) => {
      const nid = btn.getAttribute("data-del-node");
      btn.onclick = async () => {
        if (!confirm(`Xóa node "${nid}" khỏi cấu hình gateway?`)) return;
        try {
          await api(`/api/nodes/${encodeURIComponent(nid)}`, "DELETE");
          toast(`Đã xóa node ${nid}`);
          await fetchState();
        } catch (err) {
          toast(err.message, "err");
        }
      };
    });
  }

  function renderCommands(data) {
    const tbody = document.getElementById("commands-body");
    if (!data.commands.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="empty">Chưa có lệnh nào được gửi.</td></tr>`;
      return;
    }
    tbody.innerHTML = data.commands.map((c) => {
      const st = RESULT_LABELS[c.result] || { text: String(c.result ?? "--"), cls: "badge-muted" };
      const applied = c.applied_value != null ? `${c.applied_value}%` : "--";
      const latency = c.acked_at && c.created_at ? `${c.acked_at - c.created_at} ms` : "--";
      return `
        <tr>
          <td>#${c.cmd_id}</td>
          <td><strong>${esc(c.node_id)}</strong></td>
          <td>${c.target}</td>
          <td>${c.value}%</td>
          <td>${applied}</td>
          <td>${esc(c.source)}</td>
          <td><span class="badge ${st.cls}">${st.text}</span></td>
          <td>${c.retries}</td>
          <td>${latency}</td>
          <td>${fmtTime(c.created_at)}</td>
        </tr>
      `;
    }).join("");
  }

  function renderAll(data) {
    state = data;
    document.getElementById("uptime-pill").textContent = `Uptime: ${fmtUptime(data.uptime_s)}`;
    renderConnections(data);
    renderNodes(data);
    renderCommands(data);
  }

  // --- Modals ---
  function openMqttModal(m) {
    openModal(
      "Cấu hình MQTT Local (Mosquitto)",
      `
        <div class="field"><label>Host</label><input type="text" name="host" value="${esc(m.host)}" required /></div>
        <div class="field"><label>Port</label><input type="number" name="port" value="${m.port}" required /></div>
        <div class="field"><label>Username (để trống nếu anonymous)</label><input type="text" name="username" value="${esc(m.username)}" /></div>
        <div class="field"><label>Password (để trống để giữ nguyên)</label><input type="password" name="password" placeholder="••••••" /></div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" id="m-cancel">Hủy</button>
          <button type="submit" class="btn btn-primary">Lưu &amp; Kết nối lại</button>
        </div>
      `,
      async (fd) => {
        const body = {
          host: fd.get("host"),
          port: Number(fd.get("port")),
          username: fd.get("username"),
        };
        if (fd.get("password")) body.password = fd.get("password");
        await api("/api/mqtt_local", "PUT", body);
        toast("Đã lưu cấu hình MQTT local và kết nối lại");
      }
    );
    document.getElementById("m-cancel").onclick = closeModal;
  }

  function openCloudModal(c) {
    openModal(
      `Cấu hình Cloud: ${c.name}`,
      `
        <div class="field"><label>Host</label><input type="text" name="host" value="${esc(c.host)}" required /></div>
        <div class="field"><label>Port</label><input type="number" name="port" value="${c.port}" required /></div>
        <div class="field">
          <label>Access Token (để trống để giữ nguyên: ${esc(c.token_masked || "chưa có")})</label>
          <input type="password" name="token" placeholder="Nhập token mới nếu muốn đổi" />
        </div>
        <label class="field-check"><input type="checkbox" name="tls" ${c.tls ? "checked" : ""} /> Bật TLS</label>
        <label class="field-check"><input type="checkbox" name="sync_config" ${c.sync_config ? "checked" : ""} /> Đồng bộ cấu hình (Shared Attributes)</label>
        <label class="field-check"><input type="checkbox" name="enabled" ${c.enabled ? "checked" : ""} /> Kích hoạt kết nối cloud này</label>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" id="m-cancel">Hủy</button>
          <button type="submit" class="btn btn-primary">Lưu &amp; Kết nối lại</button>
        </div>
      `,
      async (fd, form) => {
        const body = {
          host: fd.get("host"),
          port: Number(fd.get("port")),
          tls: form.querySelector('[name="tls"]').checked,
          sync_config: form.querySelector('[name="sync_config"]').checked,
          enabled: form.querySelector('[name="enabled"]').checked,
        };
        if (fd.get("token")) body.token = fd.get("token");
        await api(`/api/clouds/${encodeURIComponent(c.name)}`, "PUT", body);
        toast(`Đã lưu và kết nối lại ${c.name}`);
      }
    );
    document.getElementById("m-cancel").onclick = closeModal;
  }

  function openThresholdModal(n) {
    const th = n.thresholds || {};
    openModal(
      `Chỉnh ngưỡng quạt PWM: ${n.node_id}`,
      `
        <div class="field">
          <label>Nhiệt độ bắt đầu bật quạt (ctrl_t_on, °C)</label>
          <input type="number" step="0.1" min="-40" max="60" name="ctrl_t_on" value="${th.ctrl_t_on ?? 28}" required />
        </div>
        <div class="field">
          <label>Nhiệt độ quạt chạy 100% (ctrl_t_max, °C)</label>
          <input type="number" step="0.1" min="-40" max="60" name="ctrl_t_max" value="${th.ctrl_t_max ?? 34}" required />
        </div>
        <div class="field">
          <label>Độ trễ tắt quạt (ctrl_hyst, °C — tắt khi T ≤ ctrl_t_on − ctrl_hyst)</label>
          <input type="number" step="0.1" min="0" max="20" name="ctrl_hyst" value="${th.ctrl_hyst ?? 1}" required />
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" id="m-cancel">Hủy</button>
          <button type="submit" class="btn btn-primary">Áp dụng ngưỡng</button>
        </div>
      `,
      async (fd) => {
        await api(`/api/nodes/${encodeURIComponent(n.node_id)}/config`, "PUT", {
          ctrl_t_on: Number(fd.get("ctrl_t_on")),
          ctrl_t_max: Number(fd.get("ctrl_t_max")),
          ctrl_hyst: Number(fd.get("ctrl_hyst")),
        });
        toast(`Đã cập nhật ngưỡng cho ${n.node_id}`);
      }
    );
    document.getElementById("m-cancel").onclick = closeModal;
  }

  document.getElementById("btn-add-node").onclick = () => {
    openModal(
      "Thêm Node IoT",
      `
        <div class="field"><label>Node ID (vd: node2)</label><input type="text" name="node_id" placeholder="node2" required /></div>
        <div class="field"><label>Offline timeout dự phòng (giây)</label><input type="number" name="offline_after_s" value="8" min="4" required /></div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" id="m-cancel">Hủy</button>
          <button type="submit" class="btn btn-primary">Thêm Node</button>
        </div>
      `,
      async (fd) => {
        await api("/api/nodes", "POST", {
          node_id: fd.get("node_id"),
          offline_after_s: Number(fd.get("offline_after_s")),
        });
        toast(`Đã thêm node ${fd.get("node_id")}`);
      }
    );
    document.getElementById("m-cancel").onclick = closeModal;
  };

  async function fetchState() {
    try {
      const data = await api("/api/state");
      renderAll(data);
    } catch (err) {
      toast("Không tải được trạng thái gateway", "err");
    }
  }

  document.getElementById("btn-refresh").onclick = fetchState;

  // --- Dark / Light theme ---
  const themeBtn = document.getElementById("btn-theme");
  function getTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("gw-theme", theme);
    } catch (_) {}
    if (themeBtn) {
      themeBtn.textContent = theme === "light" ? "🌙 Tối" : "☀️ Sáng";
    }
  }
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      applyTheme(getTheme() === "light" ? "dark" : "light");
    });
    applyTheme(getTheme());
  }

  function connectWs() {
    const badge = document.getElementById("ws-badge");
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => {
      badge.className = "badge badge-ok";
      badge.textContent = "Live";
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "snapshot" && msg.data) {
          renderAll(msg.data);
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      badge.className = "badge badge-warn";
      badge.textContent = "Mất kết nối WS...";
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(connectWs, 2000);
    };
  }

  fetchState();
  connectWs();
})();
