/* 老师端 —— 双机协作「请松开」提示台（原生 JS，无依赖）。
 *
 * 打开方式：
 *   /teacher.html?room=xxxxxxxx   或   /t/xxxxxxxx
 * 也可在落地页粘贴链接/房间号。
 *
 * 职责：
 *   - 轮询 /api/rooms/<id>，渲染学生发来的本轮指导页；
 *   - 实时渲染学生当前按住的实体键（带 pressId），点键帽发 nudge；
 *   - 串行约束：存在未完成 nudge 时禁用所有发送按钮；
 *   - 展示每条提示的状态：sent / shown / complied / missed / dismissed。
 */
'use strict';

(() => {
  const $ = (sel, root = document) => root.querySelector(sel);

  const state = {
    roomId: null,
    room: null,
    timer: null,
    sending: false,
    pollFailures: 0,
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(msg, ms = 2600) {
    const el = $('#toast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.hidden = true; }, ms);
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    let body = null;
    try { body = await res.json(); } catch (_) { /* 非 JSON */ }
    if (!res.ok) {
      const err = new Error(body && body.error ? body.error : `请求失败（HTTP ${res.status}）`);
      err.status = res.status;
      throw err;
    }
    return body;
  }

  function codeToLetter(code) {
    if (/^Key[A-Z]$/.test(code || '')) return code.slice(3).toLowerCase();
    return null;
  }

  const NAMED_CODES = {
    ShiftLeft: '左Shift', ShiftRight: '右Shift',
    ControlLeft: '左Ctrl', ControlRight: '右Ctrl',
    AltLeft: '左Alt', AltRight: '右Alt',
    MetaLeft: 'Win', MetaRight: 'Win',
    Space: '空格', Enter: '回车', Tab: 'Tab', CapsLock: '大写锁定',
    Backspace: '退格', Delete: '删除', Escape: 'Esc',
    ArrowUp: '↑', ArrowDown: '↓', ArrowLeft: '←', ArrowRight: '→',
    ContextMenu: '菜单', Insert: '插入', Home: 'Home', End: 'End',
    PageUp: 'PageUp', PageDown: 'PageDown',
  };

  function codeLabel(code) {
    const letter = codeToLetter(code);
    if (letter) return letter.toUpperCase();
    if (/^Digit[0-9]$/.test(code || '')) return code.slice(5);
    if (/^Numpad[0-9]$/.test(code || '')) return '小键盘' + code.slice(6);
    return NAMED_CODES[code] || code;
  }

  function brailleHTML(dots, big = false) {
    const on = new Set(dots || []);
    const order = [0, 3, 1, 4, 2, 5];
    const cells = order.map((d) => `<i class="${on.has(d) ? 'on' : ''}"></i>`).join('');
    return `<span class="braille${big ? ' big' : ''}" aria-hidden="true">${cells}</span>`;
  }

  // 从 URL（/t/xxxx、?room=xxxx）或用户粘贴的整段链接中提取房间号
  function extractRoomId(raw) {
    if (!raw) return null;
    const s = String(raw).trim();
    const pathMatch = s.match(/\/t\/([A-Za-z0-9]{4,32})/);
    if (pathMatch) return pathMatch[1];
    const qMatch = s.match(/[?&]room=([A-Za-z0-9]{4,32})/);
    if (qMatch) return qMatch[1];
    const bare = s.match(/^([A-Za-z0-9]{4,32})$/);
    return bare ? bare[1] : null;
  }

  function setConn(ok) {
    const dot = $('#connDot');
    dot.className = 'conn-dot ' + (ok ? 'ok' : 'bad');
    dot.title = ok ? '与服务连接正常' : '无法连接服务';
  }

  // -------------------------------------------------------------------------
  // 渲染
  // -------------------------------------------------------------------------
  function renderGuide(room) {
    const t = room.target || {};
    const panel = $('#guidePanel');
    const ended = !room.roundActive;
    const endText = room.roundEndReason === 'void'
      ? '本轮已失焦作废，未完成提示已收起；请等学生开始下一轮并打开新的指导页链接。'
      : '本轮试按已结束，未完成提示已收起；下一轮请使用学生新发的指导页链接。';
    const caps = (t.keys || []).map((k, i) => `
      <span class="cap-item">
        <span class="keycap">${esc(String(k).toUpperCase())}</span>
        <span class="cap-label">点${(t.dots && t.dots[i] != null) ? t.dots[i] + 1 : i + 1} · ${(t.bits >> ((t.dots && t.dots[i]) ?? i)) & 1 ? '备用键' : '原键'}</span>
      </span>`).join('');
    panel.innerHTML = `
      <div class="guide-top">
        <div class="target-group">
          ${brailleHTML(t.dots, true)}
          <div class="tg-label">
            点组 ${esc(t.label || '—')}（点 ${(t.dots || []).map((d) => d + 1).join('、') || '—'}）
            <small>摆法 #${t.layoutId ?? '—'} · 共换 ${t.swaps ?? '—'} 个备用键</small>
          </div>
        </div>
        <div class="target-keys">${caps}</div>
        <span class="round-badge ${ended ? 'ended' : 'live'}">${ended ? '本轮已结束' : '● 试按进行中'}</span>
      </div>
      ${ended ? `<div class="guide-ended">${esc(endText)}</div>` :
        '<p class="hint" style="margin-bottom:0">这是学生本轮应并击的指导键位。下方实时显示学生当前按住的实体键，点其中一枚即可发「请松开」。</p>'}`;
  }

  function renderHeld(room) {
    const box = $('#heldKeys');
    const status = $('#heldStatus');
    const held = (room.presence && room.presence.held) || [];
    const now = room.now || Date.now() / 1000;
    const age = room.presence && room.presence.updatedAt ? now - room.presence.updatedAt : Infinity;
    const teacherAge = room.teacherSeen ? now - room.teacherSeen : Infinity;

    if (!room.studentSeen && !held.length) {
      status.innerHTML = '<span class="held-state muted">学生页面还未上报按键，请确认学生已在试按并打开了共享。</span>';
    } else if (age > 3) {
      status.innerHTML = `<span class="held-state warn">学生按键上报已 ${Math.round(age)} 秒未更新（可能页面卡住或网络中断）。</span>`;
    } else if (held.length) {
      status.innerHTML = `<span class="held-state ok">学生正按住 <b>${held.length}</b> 枚实体键${teacherAge < 6 ? '' : '（本页轮询中）'}：</span>`;
    } else {
      status.innerHTML = '<span class="held-state muted">学生当前没有按住任何键。</span>';
    }

    const open = room.openNudge;
    const blocked = !!open || !room.roundActive || state.sending;
    // 仅当按键实例集合/可点状态/当前提示目标变化时才重建按钮，
    // 避免 250ms 轮询重绘把鼠标正要点击的键帽节点换掉。
    const sig = JSON.stringify({
      h: held.map((x) => [x.code, x.pressId]),
      b: blocked,
      o: open ? [open.id, open.code, open.pressId, open.status] : null,
      s: state.sending,
    });
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;

    box.innerHTML = held.map((h) => {
      const label = codeLabel(h.code);
      const isOpenTarget = open && open.code === h.code && open.pressId === h.pressId;
      return `
        <button type="button"
                class="held-key-btn ${isOpenTarget ? 'targeting' : ''}"
                data-code="${esc(h.code)}" data-press="${esc(h.pressId)}"
                ${blocked ? 'disabled' : ''}
                aria-label="让学生松开 ${esc(label)} 键（本次按下）">
          <span class="keycap held-keycap">${esc(label)}</span>
          <span class="held-btn-label">请松开 ${esc(label)}</span>
          <span class="held-press-id">${esc(h.pressId)}</span>
        </button>`;
    }).join('') || '<div class="empty held-empty">（还没有按住的键；学生按下后这里会出现可点的键帽）</div>';
  }

  const NUDGE_COPY = {
    sent: { cls: 'st-sent', title: '已发送，等待学生页确认…',
      detail: '提示已到服务端，等学生页面轮询到并核对“老师点的那次按键”是否仍按住。' },
    shown: { cls: 'st-shown', title: '学生已亮出提示，等待松开…',
      detail: '学生页正在显示「请松开」；TA 松开老师点的这一次按键后，这里会变为「已照做」。' },
    complied: { cls: 'st-complied', title: '✓ 已照做',
      detail: '学生已松开老师点的那次按键。' },
    missed: { cls: 'st-missed', title: '✕ 已错过',
      detail: '提示到达学生页时，老师点的那次按键已经松开；哪怕同一个键又按下了（新的一次按键），也判定为错过。' },
    dismissed: { cls: 'st-dismissed', title: '已收起',
      detail: '本轮试按结束或失焦作废，这条未完成的提示已自动收起。' },
  };

  function renderNudges(room) {
    const openBox = $('#openNudge');
    const logBox = $('#nudgeLog');
    const nudges = room.nudges || [];
    const open = room.openNudge;

    if (open) {
      const copy = NUDGE_COPY[open.status] || NUDGE_COPY.sent;
      const label = codeLabel(open.code);
      openBox.className = `open-nudge ${copy.cls}`;
      openBox.dataset.nudgeId = String(open.id);
      openBox.dataset.status = open.status;
      openBox.innerHTML = `
        <div class="on-title"><span class="on-dot"></span>当前提示 #${open.id}：请学生松开 <span class="keycap small-cap">${esc(label)}</span>
          <span class="on-status">${esc(copy.title)}</span></div>
        <div class="on-detail">${esc(copy.detail)}</div>
        <div class="on-meta">按键实例 ${esc(open.pressId)} · 发出于 ${fmtTime(open.createdAt)}
          ${open.shownAt ? ` · 学生显示于 ${fmtTime(open.shownAt)}` : ''}
          ${open.resolvedAt ? ` · 结束于 ${fmtTime(open.resolvedAt)}` : ''}</div>`;
    } else if (nudges.length) {
      const last = nudges[nudges.length - 1];
      const copy = NUDGE_COPY[last.status] || NUDGE_COPY.sent;
      openBox.className = `open-nudge ${copy.cls} idle`;
      openBox.innerHTML = `
        <div class="on-title">没有未完成的提示${room.roundActive ? '，可以点下一枚按住的键发「请松开」' : '（本轮已结束）'}</div>
        <div class="on-detail">上一条 #${last.id}（${esc(codeLabel(last.code))}）结果：${esc(copy.title)}</div>`;
    } else {
      openBox.className = 'open-nudge idle';
      openBox.innerHTML = '<div class="on-title">还没有发过提示</div><div class="on-detail">学生按住键后，点击下方任意键帽即可发送第一条「请松开」。</div>';
    }

    logBox.innerHTML = nudges.length ? `
      <div class="nudge-log-title">全部提示（${nudges.length} 条，新的在下）</div>
      <ol class="nudge-list">${nudges.map((n) => {
        const copy = NUDGE_COPY[n.status] || NUDGE_COPY.sent;
        return `<li class="nudge-item ${copy.cls}" data-nudge-id="${n.id}" data-status="${n.status}">
          <span class="nudge-id">#${n.id}</span>
          <span class="nudge-key"><span class="keycap small-cap">${esc(codeLabel(n.code))}</span></span>
          <span class="nudge-state-badge">${esc(copy.title)}</span>
          <span class="nudge-time">${fmtTime(n.createdAt)}</span>
        </li>`;
      }).join('')}</ol>` : '';
  }

  function fmtTime(ts) {
    if (!ts) return '';
    return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false });
  }

  function renderAll(room) {
    state.room = room;
    $('#roomBadge').hidden = false;
    $('#roomBadge').textContent = `房间 ${room.id}`;
    renderGuide(room);
    renderHeld(room);
    renderNudges(room);
  }

  // -------------------------------------------------------------------------
  // 轮询与发送
  // -------------------------------------------------------------------------
  function showLandingError(message) {
    if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    state.roomId = null;
    state.room = null;
    $('#teacherApp').hidden = true;
    $('#landingCard').hidden = false;
    const badge = $('#roomBadge');
    if (badge) badge.hidden = true;
    const msg = $('#landingMsg');
    msg.className = 'form-msg err';
    msg.textContent = message || '房间不存在或已过期，请让学生重新发送本轮指导页链接。';
    const input = $('#roomInput');
    if (input) { input.value = ''; input.focus(); }
  }

  async function poll() {
    if (!state.roomId) return;
    try {
      const room = await api(`/api/rooms/${encodeURIComponent(state.roomId)}?role=teacher`);
      state.pollFailures = 0;
      setConn(true);
      renderAll(room);
    } catch (err) {
      setConn(false);
      // 房间不存在/过期：回到落地页让老师重新粘贴链接，而不是无限重试
      if (err && err.status === 404) {
        showLandingError(err.message);
        return;
      }
      state.pollFailures += 1;
      if (state.pollFailures === 3) {
        toast('与服务的连接中断，正在自动重连…');
      }
    }
    state.timer = setTimeout(poll, 250);
  }

  async function sendNudge(code, pressId, btn) {
    if (state.sending) return;
    const room = state.room;
    if (!room) return;
    if (!room.roundActive) { toast('本轮已结束，请打开学生发来的新一轮指导页'); return; }
    if (room.openNudge) { toast('上一条提示还没处理完，处理完才能发下一条'); return; }
    state.sending = true;
    renderHeld(room);
    try {
      const body = await api(`/api/rooms/${encodeURIComponent(state.roomId)}/nudges`, {
        method: 'POST',
        body: JSON.stringify({ code, pressId }),
      });
      renderAll(body.room);
      toast(`已发出「请松开 ${codeLabel(code)}」`);
    } catch (err) {
      toast('发送失败：' + err.message);
      if (btn) btn.disabled = false;
      if (state.room) renderHeld(state.room);
    } finally {
      state.sending = false;
    }
  }

  function enterRoom(roomId) {
    const id = extractRoomId(roomId);
    const msg = $('#landingMsg');
    if (!id) {
      msg.className = 'form-msg err';
      msg.textContent = '无法识别房间号或链接，请粘贴形如 /t/xxxxxxxx 的链接。';
      return;
    }
    state.roomId = id;
    $('#landingCard').hidden = true;
    $('#teacherApp').hidden = false;
    history.replaceState(null, '', `/t/${id}`);
    if (state.timer) clearTimeout(state.timer);
    poll();
  }

  function bindEvents() {
    $('#roomForm').addEventListener('submit', (e) => {
      e.preventDefault();
      enterRoom($('#roomInput').value);
    });

    // 点按住的键帽 -> 发「请松开」（事件委托，列表每 250ms 重绘）
    $('#heldKeys').addEventListener('click', (e) => {
      const btn = e.target.closest('button.held-key-btn');
      if (!btn || btn.disabled) return;
      sendNudge(btn.dataset.code, btn.dataset.press, btn);
    });

    window.addEventListener('beforeunload', () => {
      if (state.timer) clearTimeout(state.timer);
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    const fromPath = (() => {
      const m = location.pathname.match(/\/t\/([A-Za-z0-9]{4,32})/);
      return m ? m[1] : null;
    })();
    const fromQuery = new URLSearchParams(location.search).get('room');
    const initial = fromPath || extractRoomId(fromQuery || '');
    if (initial) {
      $('#roomInput').value = initial;
      enterRoom(initial);
    } else {
      $('#roomInput').focus();
    }
    setConn(true);
  });
})();
