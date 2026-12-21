/* osu-critique web — the only JavaScript: two charts and one lazy table.
   Everything else is server-rendered. No build step, no framework. */
(function () {
  "use strict";

  /* the game's own judgement colours: a 300 is cyan, a 100 green, a 50 amber,
     a miss red. The chart is the one place they are all on screen at once. */
  const COLOR = {
    "300": "#66ccff", "100": "#88b300", "50": "#ffcc22", "miss": "#ed2d3f",
  };

  function mmss(ms) {
    if (ms == null) return "—";
    const total = Math.max(0, ms) / 1000;
    const m = Math.floor(total / 60);
    const s = total - m * 60;
    return m + ":" + (s < 10 ? "0" : "") + s.toFixed(1);
  }

  function fmt(value, digits) {
    return value == null ? "—" : Number(value).toFixed(digits);
  }

  /* ---------------------------------------------------------- hit error -- */

  function fitCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || canvas.parentElement.clientWidth;
    const height = Number(canvas.getAttribute("height")) || 220;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.height = height + "px";
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx: ctx, w: width, h: height };
  }

  function drawHitError(canvas, rows) {
    const { ctx, w, h } = fitCanvas(canvas);
    const pad = { l: 46, r: 12, t: 12, b: 26 };
    const w300 = Number(canvas.dataset.w300) || 25;
    const w100 = Number(canvas.dataset.w100) || 66;
    const w50 = Number(canvas.dataset.w50) || 108;
    const points = rows.filter((r) => r.error_ms != null);
    // a miss has no hit error; it is drawn as a red tick along the top edge
    const misses = rows.filter((r) => r.result === "miss" && r.t != null);
    if (!points.length && !misses.length) return;
    const times = points.concat(misses).map((r) => r.t);

    const tMin = Math.min(...times);
    const tMax = Math.max(...times);
    const span = Math.max(1, tMax - tMin);
    const limit = Math.max(w50 * 1.25, ...points.map((r) => Math.abs(r.error_ms)));
    pad.t = 22;   // room for the miss ticks and the unit

    const x = (t) => pad.l + ((t - tMin) / span) * (w - pad.l - pad.r);
    const y = (e) => pad.t + ((limit - e) / (2 * limit)) * (h - pad.t - pad.b);

    ctx.clearRect(0, 0, w, h);
    ctx.font = "11px 'JetBrains Mono', ui-monospace, monospace";
    ctx.textBaseline = "middle";

    // window bands (300 tightest, 50 widest)
    [[w50, "#ed2d3f12"], [w100, "#ffcc220f"], [w300, "#66ccff10"]].forEach(([band, fill]) => {
      ctx.fillStyle = fill;
      ctx.fillRect(pad.l, y(band), w - pad.l - pad.r, y(-band) - y(band));
    });
    ctx.strokeStyle = "#3a3155";
    ctx.beginPath();
    ctx.moveTo(pad.l, y(0));
    ctx.lineTo(w - pad.r, y(0));
    ctx.stroke();

    // y labels
    ctx.fillStyle = "#6f6588";
    ctx.textAlign = "right";
    [limit, limit / 2, 0, -limit / 2, -limit].forEach((v) => {
      ctx.fillText((v > 0 ? "+" : "") + v.toFixed(0), pad.l - 6, y(v));
    });
    ctx.textAlign = "left";
    ctx.fillText("ms", 4, 8);
    if (misses.length) {
      ctx.fillStyle = COLOR.miss || "#ed2d3f";
      ctx.fillText(`miss ×${misses.length}`, pad.l + 4, 8);
      ctx.strokeStyle = COLOR.miss || "#ed2d3f";
      ctx.lineWidth = 2;
      misses.forEach((r) => {
        ctx.beginPath();
        ctx.moveTo(x(r.t), pad.t - 8);
        ctx.lineTo(x(r.t), pad.t - 1);
        ctx.stroke();
      });
      ctx.lineWidth = 1;
      ctx.fillStyle = "#6f6588";
    }
    // x labels: pin the ends to their edges so the first and last are not
    // half-clipped by the canvas
    [0, 0.5, 1].forEach((f) => {
      ctx.textAlign = f === 0 ? "left" : f === 1 ? "right" : "center";
      ctx.fillText(mmss(tMin + span * f), pad.l + (w - pad.l - pad.r) * f, h - 12);
    });

    points.forEach((r) => {
      ctx.fillStyle = COLOR[r.result] || "#a196ba";
      ctx.globalAlpha = r.result === "300" ? 0.6 : 0.95;
      ctx.beginPath();
      ctx.arc(x(r.t), y(r.error_ms), r.result === "300" ? 1.8 : 2.8, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.globalAlpha = 1;
  }

  /* ------------------------------------------------------ object table --- */

  const COLUMNS = [
    ["i", "#", 0], ["t", "time", 0], ["kind", "kind", 0],
    ["result", "result", 0], ["error_ms", "error", 1],
    ["aim_r", "aim r", 2], ["spacing_r", "spacing r", 2],
    ["snap", "snap", 0], ["bpm_eff", "bpm", 0],
    ["angle_deg", "angle", 0], ["pattern", "pattern", 0],
    ["key", "key", 0], ["cursor_speed", "speed", 2],
  ];

  function buildTable(host, rows) {
    const table = document.createElement("table");
    table.className = "data tight";
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    COLUMNS.forEach(([, label, numeric]) => {
      const th = document.createElement("th");
      th.textContent = label;
      if (numeric) th.className = "num";
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const frag = document.createDocumentFragment();
    rows.forEach((r) => {
      const tr = document.createElement("tr");
      tr.className = "res-" + r.result;
      COLUMNS.forEach(([key, , digits]) => {
        const td = document.createElement("td");
        if (digits) td.className = "num";
        let value = r[key];
        if (key === "t") value = mmss(value);
        else if (typeof value === "number") value = fmt(value, digits);
        td.textContent = value == null ? "—" : String(value);
        tr.appendChild(td);
      });
      frag.appendChild(tr);
    });
    tbody.appendChild(frag);
    table.appendChild(tbody);
    host.replaceChildren(table);
  }

  /* One request per run, cached for the life of the page. The chart redraws on
     every resize, and a phone's URL bar collapsing fires resize constantly: it
     used to refetch the whole objects JSON (135 KB here) each time. */
  const objectDocs = new Map();

  function loadObjects(runId) {
    if (!objectDocs.has(runId)) {
      const request = fetch("/api/objects/" + encodeURIComponent(runId))
        .then((res) => {
          if (!res.ok) throw new Error(res.status);
          return res.json();
        })
        .catch((err) => { objectDocs.delete(runId); throw err; });
      objectDocs.set(runId, request);
    }
    return objectDocs.get(runId);
  }

  async function loadAllObjects(runId, host, button) {
    if (button) { button.disabled = true; button.textContent = "loading…"; }
    host.replaceChildren(Object.assign(document.createElement("p"),
      { className: "muted", textContent: "loading the object table…" }));
    try {
      const doc = await loadObjects(runId);
      buildTable(host, doc.objects || []);
      if (button) button.remove();
    } catch (err) {
      const msg = "could not load the objects (" + err.message + ")";
      if (button) { button.disabled = false; button.textContent = msg; }
      host.replaceChildren(Object.assign(document.createElement("p"),
        { className: "muted", textContent: msg }));
    }
  }

  /* ---------------------------------------------------------------- rail -- */

  /* Highlight the rail entry for the last block that crossed the reading line.
     Deliberately not an IntersectionObserver: a fold that opens or closes moves
     every block below it without scrolling, and reconstructing "what is on
     screen" from enter/leave events gets subtle. Seven bounding rects per frame
     is cheap and cannot desync. */
  function initRail() {
    const rail = document.querySelector(".rail");
    if (!rail) return;
    const links = Array.from(rail.querySelectorAll("a[data-spy]"));
    const targets = links.map((a) => document.getElementById(a.dataset.spy))
      .filter(Boolean);
    if (!targets.length) return;
    let current = null;
    const pick = () => {
      const line = window.innerHeight * 0.28;
      let id = targets[0].id;
      targets.forEach((t) => {
        if (t.getBoundingClientRect().top <= line) id = t.id;
      });
      // a short page cannot scroll its last blocks past the line: the bottom wins
      if (window.innerHeight + window.scrollY
          >= document.documentElement.scrollHeight - 4) {
        id = targets[targets.length - 1].id;
      }
      if (id === current) return;
      current = id;
      links.forEach((a) => a.classList.toggle("active", a.dataset.spy === id));
      // on a phone the rail is a horizontal strip: keep the active chip in view
      if (rail.scrollWidth > rail.clientWidth + 2) {
        const active = links.find((a) => a.dataset.spy === id);
        if (active) {
          const left = active.offsetLeft
            - (rail.clientWidth - active.offsetWidth) / 2;
          rail.scrollTo({ left: Math.max(0, left), behavior: "smooth" });
        }
      }
    };
    let queued = false;
    const schedule = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; pick(); });
    };
    // The mobile rail sticks *below* the header, so it needs the header's real
    // height. Hardcoding a padding that moves with the font is exactly how the
    // rail ended up parked underneath the bar (measured: top 0, header 61.5px).
    const topbar = document.querySelector(".topbar");
    const measure = () => {
      const style = document.documentElement.style;
      if (topbar) {
        style.setProperty("--topbar-h",
                          Math.round(topbar.getBoundingClientRect().height) + "px");
      }
      style.setProperty("--rail-h",
                        Math.round(rail.getBoundingClientRect().height) + "px");
    };
    measure();
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", measure);
    window.addEventListener("resize", schedule);
    document.addEventListener("toggle", schedule, true);
    pick();
  }

  /* -------------------------------------------------------- annotations -- */

  function mapClock(ms, scale) {
    const total = Math.max(0, ms) / 1000 / (scale || 1);
    const m = Math.floor(total / 60);
    const sec = total - m * 60;
    return m + ":" + (sec < 10 ? "0" : "") + sec.toFixed(3);
  }

  function initAnnotations(runEl) {
    const scale = Number(runEl.dataset.rowsScale) || 1;
    const slider = document.getElementById("playhead");
    const label = document.getElementById("playhead-label");
    const hidden = document.getElementById("t-map");
    const stamp = document.getElementById("stamp");
    const clear = document.getElementById("clear-stamp");
    if (!slider || !label || !hidden) return;

    const show = () => {
      label.textContent = mapClock(Number(slider.value), scale);
    };
    slider.addEventListener("input", show);

    if (stamp) {
      stamp.addEventListener("click", () => {
        hidden.value = (Number(slider.value) / 1000 / scale).toFixed(3);
        label.classList.add("stamped");
        show();
      });
    }
    if (clear) {
      clear.addEventListener("click", () => {
        hidden.value = "";
        label.classList.remove("stamped");
      });
    }

    // clicking an object row parks the playhead there (row clock -> slider)
    document.querySelectorAll(".obj-row[data-t]").forEach((row) => {
      row.addEventListener("click", () => {
        slider.value = row.dataset.t;
        show();
      });
    });
    show();
  }

  /* ------------------------------------------------------------ boards -- */

  const BOARD_W = 512;
  const BOARD_H = 384;

  function drawBoard(canvas, board, radius) {
    const ctx = canvas.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#0c0f16";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    const chain = board.chain || [];
    if (!chain.length) return;
    const r = Math.max(8, radius || 40);

    // zoom to the five-note window: at full playfield scale the chain is a few
    // tiny dots in a big rectangle, which is not a picture of anything
    const xs = chain.map((c) => c.x);
    const ys = chain.map((c) => c.y);
    const pad = r * 1.15;
    let minX = Math.min(...xs) - r - pad, maxX = Math.max(...xs) + r + pad;
    let minY = Math.min(...ys) - r - pad, maxY = Math.max(...ys) + r + pad;
    const minSpan = r * 9;
    for (const axis of ["x", "y"]) {
      const lo = axis === "x" ? minX : minY;
      const hi = axis === "x" ? maxX : maxY;
      if (hi - lo < minSpan) {
        const mid = (lo + hi) / 2;
        const half = minSpan / 2;
        if (axis === "x") { minX = mid - half; maxX = mid + half; }
        else { minY = mid - half; maxY = mid + half; }
      }
    }
    const sx = canvas.width / (maxX - minX);
    const sy = canvas.height / (maxY - minY);
    const scale = Math.min(sx, sy);
    const offX = (canvas.width - (maxX - minX) * scale) / 2;
    const offY = (canvas.height - (maxY - minY) * scale) / 2;
    ctx.setTransform(scale, 0, 0, scale, offX - minX * scale, offY - minY * scale);

    // the path the hand had to travel
    ctx.strokeStyle = "#ffffff2b";
    ctx.lineWidth = 2 / scale;
    ctx.setLineDash([9 / scale, 7 / scale]);
    ctx.beginPath();
    chain.forEach((c, i) => (i ? ctx.lineTo(c.x, c.y) : ctx.moveTo(c.x, c.y)));
    ctx.stroke();
    ctx.setLineDash([]);

    chain.forEach((c) => {
      const miss = c.i === board.i;
      ctx.beginPath();
      ctx.arc(c.x, c.y, r, 0, Math.PI * 2);
      ctx.fillStyle = miss ? "#ff5f6d3d" : "#ff66aa10";
      ctx.fill();
      ctx.lineWidth = miss ? 3.5 : 2;
      ctx.strokeStyle = miss ? "#ff5f6d" : "#ff66aa77";
      ctx.stroke();
      if (c.kind === "Slider") {
        ctx.beginPath();
        ctx.arc(c.x, c.y, r + 6, 0, Math.PI * 2);
        ctx.strokeStyle = "#ffffff14";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
      if (miss) {
        // a double ring so the miss reads at a glance even in a small card
        ctx.beginPath();
        ctx.arc(c.x, c.y, r * 0.42, 0, Math.PI * 2);
        ctx.strokeStyle = "#ff5f6d";
        ctx.lineWidth = 2.5;
        ctx.stroke();
      }
    });
  }

  function drawHeat(canvas, heat) {
    const ctx = canvas.getContext("2d");
    const s = canvas.width / BOARD_W;
    ctx.setTransform(s, 0, 0, s, 0, 0);
    ctx.clearRect(0, 0, BOARD_W, BOARD_H);
    ctx.fillStyle = "#0c0f16";
    ctx.fillRect(0, 0, BOARD_W, BOARD_H);
    ctx.strokeStyle = "#242c3d";
    ctx.lineWidth = 2;
    ctx.strokeRect(1, 1, BOARD_W - 2, BOARD_H - 2);
    heat.forEach((p) => {
      const near = p.closest_r != null ? Math.max(0, 1 - p.closest_r / 3) : 0.3;
      ctx.beginPath();
      ctx.arc(p.x, p.y, 7 + near * 9, 0, Math.PI * 2);
      ctx.fillStyle = "rgb(255,95,109," + (0.25 + near * 0.55).toFixed(2) + ")";
      ctx.fill();
    });
  }

  function initBoards() {
    const data = document.getElementById("boards-data");
    if (!data) return;
    let boards;
    try { boards = JSON.parse(data.textContent); } catch (e) { return; }

    const host = document.getElementById("miss-boards");
    if (host) {
      (boards.misses || []).forEach((board, idx) => {
        const fig = document.createElement("figure");
        fig.className = "board-fig";
        const canvas = document.createElement("canvas");
        canvas.className = "board";
        canvas.width = BOARD_W;
        canvas.height = BOARD_H;
        fig.appendChild(canvas);
        const cap = document.createElement("figcaption");
        const when = document.createElement("span");
        when.className = "chip";
        when.textContent = mmss(board.t);
        cap.appendChild(when);
        const detail = document.createElement("span");
        detail.className = "muted";
        detail.textContent =
          " closest " + fmt(board.closest_r, 2) + "r" +
          (board.turn_deg != null ? " · turn " + fmt(board.turn_deg, 0) + "°" : "") +
          (board.press_ms != null ? " · press " + fmt(board.press_ms, 0) + " ms" : "");
        cap.appendChild(detail);
        fig.appendChild(cap);
        host.appendChild(fig);
        drawBoard(canvas, board, boards.radius);
      });
    }

    const heatCanvas = document.getElementById("miss-heat");
    if (heatCanvas && boards.heat && boards.heat.length) {
      drawHeat(heatCanvas, boards.heat);
    }
  }

  /* ---------------------------------------------------------------- copy -- */

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      /* plain-http LAN pages have no clipboard API — fall back to the old way */
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    ta.remove();
    return ok;
  }

  function initCopy() {
    const button = document.getElementById("copy-report");
    const holder = document.getElementById("report-text");
    if (!button || !holder) return;
    let text = "";
    try {
      text = JSON.parse(holder.textContent || '""');
    } catch (err) {
      text = holder.textContent || "";
    }
    const label = button.textContent;

    const showText = () => {
      const fold = button.closest("details");
      if (!fold) return;
      let pre = fold.querySelector("#report-copy");
      if (!pre) {
        pre = document.createElement("pre");
        pre.className = "report";
        pre.id = "report-copy";
        pre.textContent = text;
        fold.appendChild(pre);
      }
      fold.open = true;
      pre.scrollIntoView({ block: "nearest" });
    };

    button.addEventListener("click", async (ev) => {
      ev.preventDefault();      // a button inside <summary> would toggle the fold
      ev.stopPropagation();
      if (!text) { showText(); return; }
      const ok = await copyText(text);
      if (ok) {
        button.textContent = "copied";
        setTimeout(() => { button.textContent = label; }, 1600);
      } else {
        /* no clipboard at all: put the text on screen instead of failing quietly */
        button.textContent = "select + ctrl+c";
        setTimeout(() => { button.textContent = label; }, 4000);
        showText();
      }
    });
  }

  /* ------------------------------------------------------------ pickers -- */

  /* Load the next page of a picker list when its sentinel scrolls into view.
     The observer is rooted at the list itself, because the list is its own
     scroll container: htmx's `revealed` only watches the document, so it never
     fires here. Each page ends with a fresh sentinel, so this re-arms. */
  function watchMore(list) {
    const sentinel = list.querySelector("li.more[data-more]");
    if (!sentinel || !("IntersectionObserver" in window)) return;
    const io = new IntersectionObserver(async (entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      io.disconnect();
      const url = sentinel.dataset.more;
      sentinel.removeAttribute("data-more");
      let html = "";
      try {
        const res = await fetch(url);
        if (!res.ok) throw new Error(res.status);
        html = await res.text();
      } catch (err) {
        sentinel.replaceChildren(Object.assign(document.createElement("span"),
          { className: "muted", textContent: "could not load more (" + err.message + ")" }));
        return;
      }
      const holder = document.createElement("template");
      holder.innerHTML = html;
      const nodes = Array.from(holder.content.children);
      sentinel.replaceWith(...nodes);
      watchMore(list);
    }, { root: list, rootMargin: "200px" });
    io.observe(sentinel);
  }

  function initPickers() {
    document.querySelectorAll(".picklist").forEach(watchMore);
  }

  /* ------------------------------------------------------- scope critique -- */

  function initScope() {
    const form = document.getElementById("scope-form");
    const body = document.getElementById("answer-body");
    const summary = document.getElementById("copy-summary");
    const text = (document.getElementById("scope-text") || {}).textContent || "";
    if (summary) {
      summary.addEventListener("click", async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const label = summary.textContent;
        const ok = await copyText(text);
        summary.textContent = ok ? "copied" : "select + ctrl+c";
        setTimeout(() => { summary.textContent = label; }, 1600);
      });
    }
    if (!form || !body) return;
    // The phone action bar sits at the bottom of the window and submits this
    // form through its `form=` attribute, so it is a second button for one form.
    const buttons = [form.querySelector("button[type=submit]"),
                     document.querySelector('button[form="scope-form"]')]
      .filter(Boolean);
    const labels = buttons.map((b) => b.textContent);
    const setButtons = (fn) => buttons.forEach((b, i) => fn(b, labels[i]));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      setButtons((b) => { b.disabled = true; b.textContent = "thinking…"; });
      body.hidden = false;
      body.textContent = "";
      try {
        const res = await fetch(form.action, {
          method: "POST",
          headers: { "Accept": "text/event-stream" },
          body: new URLSearchParams(new FormData(form)),
        });
        if (!res.ok || !res.body) {
          const detail = await res.text();
          body.textContent = "[" + res.status + "] " + detail.slice(0, 400);
          setButtons((b, label) => { b.disabled = false; b.textContent = label; });
          return;
        }
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let url = null;
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split("\n\n");
          buffer = frames.pop() || "";
          for (const frame of frames) {
            if (!frame.startsWith("data: ")) continue;
            const payload = frame.slice(6).trim();
            if (payload === "[DONE]") continue;
            let obj;
            try { obj = JSON.parse(payload); } catch (err) { continue; }
            if (obj.delta) body.textContent += obj.delta;
            else if (obj.error) body.textContent += "\n\n[error] " + obj.error;
            else if (obj.done) {
              url = obj.url;
              setButtons((b) => { b.textContent = "open"; });
            }
          }
        }
        if (url) window.location.assign(url);
      } catch (err) {
        body.textContent += "\n\n[network error] " + err.message;
      } finally {
        setButtons((b, label) => {
          b.disabled = false;
          if (b.textContent === "thinking…") b.textContent = label;
        });
      }
    });
  }

  /* ------------------------------------------------------- song select -- */

  /* One song-select list, toggled in place. The server renders every item and
     hides all but the selected one, so this only flips `hidden` and a few
     classes; without script every control is still a ?<param>=<key> link.
     Hooks (all inside the [data-ss="<param>"] root):
       data-ss-pick="<key>"  a control that selects <key> (panel, group, reroll)
       data-ss-item="<key>"  the list panel for <key> (gets .exp + aria-current)
       data-ss-in="<group>"  a panel shown only while its group is open
       data-ss-group="<g>"   a group header (gets .open + aria-expanded)
       data-ss-for="<key>"   anything shown only while <key> is selected
       data-ss-cover="<url>" on a [data-ss-for] pane: the backdrop for <key>
       data-ss-bg            the backdrop layer, cross-faded to the new cover
       data-ss-list          the list; ArrowUp/ArrowDown move the selection
       data-ss-role="<r>"    focus follows a control to the new pane's twin */
  function initSongSelect(root) {
    const param = root.dataset.ss || "pick";
    const items = Array.from(root.querySelectorAll("[data-ss-item]"));
    if (!items.length) return;
    const order = items.map((el) => el.dataset.ssItem);
    const selected = items.find((el) => el.getAttribute("aria-current") === "true");
    let current = (selected || items[0]).dataset.ssItem;
    let coverToken = 0;

    function swapCover(url) {
      if (!url) return;
      const token = ++coverToken;
      const img = new Image();
      img.onload = img.onerror = () => {
        if (token !== coverToken) return;
        const under = Array.from(root.querySelectorAll("[data-ss-bg]"));
        const top = under[under.length - 1];
        if (!top) return;
        const layer = top.cloneNode(false);
        layer.style.backgroundImage = `url("${url}")`;
        layer.classList.add("ss-fade");
        top.after(layer);
        layer.getBoundingClientRect();  // commit the faded state before fading in
        layer.classList.remove("ss-fade");
        // only the layers below this one: a quicker click may have added another
        setTimeout(() => under.forEach((el) => el.remove()), 450);
      };
      img.src = url;
    }

    function select(key) {
      const at = order.indexOf(key);
      if (at < 0 || key === current) return;
      const had = document.activeElement;
      const role = had && root.contains(had) ? had.dataset.ssRole : null;
      current = key;
      const group = items[at].dataset.ssIn;
      root.querySelectorAll("[data-ss-for]").forEach((el) => {
        el.hidden = el.dataset.ssFor !== key;
      });
      root.querySelectorAll("[data-ss-in]").forEach((el) => {
        el.hidden = el.dataset.ssIn !== group;
      });
      root.querySelectorAll("[data-ss-group]").forEach((el) => {
        const open = el.dataset.ssGroup === group;
        el.classList.toggle("open", open);
        el.setAttribute("aria-expanded", open ? "true" : "false");
      });
      items.forEach((el) => {
        const on = el.dataset.ssItem === key;
        el.classList.toggle("exp", on);
        if (on) el.setAttribute("aria-current", "true");
        else el.removeAttribute("aria-current");
      });
      const pane = root.querySelector(`[data-ss-for="${CSS.escape(key)}"][data-ss-cover]`);
      if (pane) swapCover(pane.dataset.ssCover);
      // the address follows, so a refresh or a shared link shows the same pick;
      // replaceState neither scrolls nor stacks history entries
      const url = new URL(window.location.href);
      url.searchParams.set(param, key);
      window.history.replaceState(window.history.state, "", url);
      // a control that just got hidden (reroll, queue) hands focus to its twin
      if (had && had.closest("[hidden]")) {
        const twin = role && root.querySelector(`[data-ss-for="${CSS.escape(key)}"] [data-ss-role="${role}"]`);
        (twin || items[at]).focus({ preventScroll: true });
      }
    }

    root.addEventListener("click", (ev) => {
      const ctl = ev.target.closest("[data-ss-pick]");
      if (!ctl || !root.contains(ctl)) return;
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      ev.preventDefault();
      select(ctl.dataset.ssPick);
    });
    const list = root.querySelector("[data-ss-list]");
    if (list) {
      list.addEventListener("keydown", (ev) => {
        if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
        ev.preventDefault();
        const step = ev.key === "ArrowDown" ? 1 : -1;
        const key = order[(order.indexOf(current) + step + order.length) % order.length];
        select(key);
        const el = items[order.indexOf(key)];
        el.focus({ preventScroll: true });
        el.scrollIntoView({ block: "nearest" });
      });
    }
  }

  /* --------------------------------------------------------------- init -- */

  document.addEventListener("DOMContentLoaded", () => {
    initRail();
    initPickers();
    initScope();
    document.querySelectorAll("[data-ss]").forEach(initSongSelect);
    const run = document.querySelector("[data-run-id]");
    if (run) {
      const canvas = document.getElementById("hiterror");
      const runId = run.dataset.runId;
      if (canvas) {
        const redraw = () => {
          loadObjects(runId)
            .then((doc) => drawHitError(canvas, doc.objects || []))
            .catch(() => {});
        };
        redraw();
        let timer = null;
        window.addEventListener("resize", () => {
          clearTimeout(timer);
          timer = setTimeout(redraw, 200);
        });
      }
      initAnnotations(run);
      initBoards();
      const digestForm = document.getElementById("digest-form");
      if (digestForm) {
        digestForm.addEventListener("submit", () => {
          const btn = document.getElementById("digest-run");
          if (btn) {
            btn.disabled = true;
            btn.textContent = "digesting… (up to a minute)";
          }
        });
      }
      const critiqueForm = document.getElementById("critique-form");
      if (critiqueForm) {
        critiqueForm.addEventListener("submit", (ev) => {
          ev.preventDefault();
          streamCritique(critiqueForm,
                         document.getElementById("critique-body"),
                         critiqueForm.querySelector("button[type=submit]"));
        });
      }
      initCopy();
      const allDetails = document.getElementById("all-objects-details");
      if (allDetails) {
        allDetails.addEventListener("toggle", () => {
          const host = document.getElementById("object-table");
          if (!allDetails.open || !host || host.dataset.loaded) return;
          host.dataset.loaded = "1";
          loadAllObjects(runId, host, null);
        });
      }
    }
  });
})();
