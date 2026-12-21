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

  /* One song-select list, moved through in place. The server renders every item
     and hides all but the selected one; without script every control is still a
     ?<param>=<key> link.
     Hooks (all inside the [data-ss="<param>"] root):
       data-ss-pick="<key>"  a control that selects <key> (panel, group header)
       data-ss-next          a control that selects the next item on screen (reroll)
       data-ss-item="<key>"  the list panel for <key> (gets .exp + aria-current)
       data-ss-in="<group>"  a panel shown only while its group is open
       data-ss-group="<g>"   a group header (gets .open + aria-expanded)
       data-ss-for="<key>"   anything shown only while <key> is selected
       data-ss-kind="<k>"    on a [data-ss-for]: how it looks; two of one kind
                             swap silently, two of different kinds cross-fade
       data-ss-cover="<url>" on a [data-ss-for] pane: the backdrop for <key>
       data-ss-bg            the backdrop layer, cross-faded to the new cover
       data-ss-pos           the selected item's place in the list, from 1
       data-ss-list          the list, its rows as direct children; ArrowUp and
                             ArrowDown move the selection
       data-ss-role="<r>"    focus follows a control to the new variant's twin

     `hidden` is the truth and flips at once, so a click mid-animation always
     hits the latest pick. Motion is laid over it (FLIP): what leaves keeps
     drawing as .ss-out, inert, until its animation ends, and everything starts
     from where it is drawn now, so a quick second click bends the movement
     instead of queueing one.

     The numbers are lazer's (ppy/osu 2684b57, osu.Game):
       rows, vertical    half the way every 50 ms  Carousel.cs:996
       rows, sideways    400 ms OutQuint           Panel.cs:34,380
       a row arriving    from its upper neighbour's place, Carousel.cs:1141;
                         fades in 400 ms OutQuint  Panel.cs:298
       a row leaving     +100 px, 200 ms Out       Carousel.cs:1155; it fades
                         along with that, not in lazer's 150 ms OutQuint, which
                         in a list of a few rows is a pop
       details wedge     -100 px, 300 ms OutQuint  BeatmapMetadataWedge.cs:260-273
       backdrop          500 ms OutQuint           BackgroundScreenBeatmap.cs:116
       footer button     150 ms OutQuint           ScreenFooterButton.cs:246
       quick changes     settle for 150 ms first   SongSelect.cs:71 */
  const SS = { rowHalf: 50, rowY: 500, row: 400, rowOut: 200, rowOutX: 100,
               pane: 300, paneX: -100, cover: 500, button: 150, settle: 150 };
  const outQuint = (t) => 1 - Math.pow(1 - t, 5);
  const outQuad = (t) => 1 - (1 - t) * (1 - t);
  const OUT_QUINT = "cubic-bezier(.23, 1, .32, 1)";

  /* What moves in place, on every page that has something to switch: one running
     animation per element, each new one starting from where the last one had got
     to, so rapid clicks retarget instead of queueing. */
  function makeMotion() {
    const still = window.matchMedia("(prefers-reduced-motion: reduce)");
    const running = new Map();  // element -> its one animation

    const drawn = (el) => !el.hidden || el.classList.contains("ss-out");

    /* where the element is drawn now, mid-animation or not */
    function pose(el) {
      const cs = getComputedStyle(el);
      const m = new DOMMatrixReadOnly(cs.transform === "none" ? "" : cs.transform);
      return { x: m.e, y: m.f, o: Number(cs.opacity) };
    }

    function stop(el) {
      const anim = running.get(el);
      if (anim) anim.cancel();
      running.delete(el);
      if (el.classList.contains("ss-out")) {
        el.classList.remove("ss-out");
        el.inert = false;
        ["left", "top", "width"].forEach((k) => el.style.removeProperty(k));
      }
    }

    function play(el, frames, options) {
      const anim = el.animate(frames, { fill: "forwards", ...options });
      running.set(el, anim);
      // stop() drops the forwards fill and, on the way out, .ss-out with it
      anim.onfinish = () => { if (running.get(el) === anim) stop(el); };
    }

    /* two curves on one transform (lazer damps Y and eases X), so sample them */
    function glide(el, from, to, ms, ease) {
      const total = from.y === to.y ? ms : Math.max(ms, SS.rowY);
      const steps = Math.ceil(total / 16);
      const frames = [];
      for (let i = 0; i <= steps; i++) {
        const t = (i / steps) * total;
        const k = ease(Math.min(1, t / ms));
        const left = i === steps ? 0 : Math.pow(0.5, t / SS.rowHalf);
        frames.push({
          transform: `translate(${(from.x + (to.x - from.x) * k).toFixed(2)}px, ${(to.y + (from.y - to.y) * left).toFixed(2)}px)`,
          opacity: (from.o + (to.o - from.o) * k).toFixed(3),
        });
      }
      play(el, frames, { duration: total });
    }

    /* the list: note where each row is drawn, change it, glide from there */
    function moveRows(rows, change) {
      if (still.matches) {
        // no movement: what is new still fades in
        const were = rows.map((el) => !el.hidden);
        rows.forEach(stop);
        change();
        rows.forEach((el, i) => {
          if (!el.hidden && !were[i]) play(el, [{ opacity: 0 }, { opacity: 1 }], { duration: SS.button });
        });
        return;
      }
      const was = rows.map((el) => {
        // no height: a stylesheet keeps the row out (the overview's short list)
        if (!drawn(el) || !el.offsetHeight) return null;
        const p = pose(el);
        return { left: el.offsetLeft, top: el.offsetTop, width: el.offsetWidth,
                 out: el.classList.contains("ss-out"), p };
      });
      // rows on their way out keep going unless they are wanted back
      const leaving = rows.filter((el, i) => was[i] && was[i].out);
      rows.forEach((el) => { if (!leaving.includes(el)) stop(el); });
      change(() => {
        rows.forEach((el, i) => {
          const a = was[i];
          if (!el.hidden) {
            if (a && a.out) stop(el);
          } else if (a && !a.out) {
            // out of the flow at the same place, before anything lays out: a
            // moment of display:none would end its own colour transitions
            el.classList.add("ss-out");
            el.inert = true;
            el.style.left = `${a.left}px`;
            el.style.top = `${a.top}px`;
            el.style.width = `${a.width}px`;
          }
        });
      });
      const now = rows.map((el) => (el.hidden || !el.offsetHeight ? null : { left: el.offsetLeft, top: el.offsetTop }));
      let above = null;  // where the row above starts from
      rows.forEach((el, i) => {
        const a = was[i];
        const b = now[i];
        if (b) {
          const from = a
            ? { x: a.left + a.p.x - b.left, y: a.top + a.p.y - b.top, o: a.p.o }
            : { x: 0, y: above === null ? 0 : above - b.top, o: 0 };
          above = b.top + from.y;
          if (from.x || from.y || from.o < 1) glide(el, from, { x: 0, y: 0, o: 1 }, SS.row, outQuint);
        } else if (a && !a.out) {
          glide(el, a.p, { x: a.p.x + SS.rowOutX, y: a.p.y, o: 0 }, SS.rowOut, outQuad);
        }
      });
    }

    /* the details and the footer slots: the old and the new share one place */
    function swap(el, show, x, ms) {
      if (show !== el.hidden) return;  // already there, or already leaving
      const fresh = !drawn(el);
      const p = fresh ? { x, o: 0 } : pose(el);
      stop(el);
      el.hidden = !show;
      if (!ms) return;
      if (!show) {
        el.classList.add("ss-out");
        el.inert = true;
      }
      const at = (px, o) => ({ transform: `translateX(${px}px)`, opacity: o });
      play(el, [at(p.x, p.o), show ? at(0, 1) : at(x, 0)], { duration: ms, easing: OUT_QUINT });
    }

    return { still, moveRows, swap, play, drawn };
  }

  function initSongSelect(root) {
    const param = root.dataset.ss || "pick";
    const items = Array.from(root.querySelectorAll("[data-ss-item]"));
    if (!items.length) return;
    const list = root.querySelector("[data-ss-list]");
    let rows = list ? Array.from(list.children) : [];
    const swaps = Array.from(root.querySelectorAll("[data-ss-for]")).filter((el) => !rows.includes(el));
    let order = items.map((el) => el.dataset.ssItem);
    const selected = items.find((el) => el.getAttribute("aria-current") === "true");
    let current = (selected || items[0]).dataset.ssItem;
    const { still, moveRows, swap } = makeMotion();
    /* A cover ready to show: decoded, and with the backdrop's CSS blur drawn into
       it once, small. Firefox recomputes a live 20px blur over the whole card on
       every frame of a fade. Resolves to null when the cover does not load. */
    const covers = new Map();
    function cover(url) {
      if (!covers.has(url)) covers.set(url, bake(url).catch(() => null));
      return covers.get(url);
    }
    async function bake(url) {
      const img = new Image();
      img.src = url;
      await img.decode();
      const bg = root.querySelector("[data-ss-bg]:not(.baked)") || root.querySelector("[data-ss-bg]");
      const filter = bg.dataset.ssFilter || getComputedStyle(bg).filter;
      bg.dataset.ssFilter = filter;  // clones carry it on once .baked turns it off
      const radius = /blur\(([\d.]+)px\)/.exec(filter);
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");
      if (!radius || !ctx || !("filter" in ctx)) return { url, baked: false };
      canvas.width = Math.min(320, img.naturalWidth);
      canvas.height = Math.max(1, Math.round(canvas.width * img.naturalHeight / img.naturalWidth));
      // the width `background-size: cover` would draw it at
      const wide = Math.max(bg.offsetWidth, bg.offsetHeight * canvas.width / canvas.height);
      ctx.filter = filter.replace(radius[0], `blur(${radius[1] * canvas.width / wide}px)`);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      const small = new Image();
      small.src = canvas.toDataURL();
      await small.decode();
      return { url: small.src, baked: true };
    }
    function paint(layer, url, ready) {
      layer.style.backgroundImage = `url("${ready.url}")`;
      layer.classList.toggle("baked", ready.baked);
      layer.dataset.ssUrl = url;
    }

    /* the backdrop: a new layer over the old ones, which go once it covers them */
    async function swapCover(url) {
      const ready = await cover(url);
      const under = Array.from(root.querySelectorAll("[data-ss-bg]"));
      const top = under[under.length - 1];
      const pane = paneFor(current);
      if (!top || !pane || pane.dataset.ssCover !== url || top.dataset.ssUrl === url) return;
      const layer = top.cloneNode(false);
      paint(layer, url, ready || { url, baked: false });
      top.after(layer);
      layer.animate([{ opacity: 0 }, { opacity: 1 }],
                    { duration: still.matches ? SS.button : SS.cover, easing: OUT_QUINT })
        .onfinish = () => under.forEach((el) => el.remove());
    }

    const paneFor = (key) => root.querySelector(`[data-ss-for="${CSS.escape(key)}"][data-ss-cover]`);

    /* the cover and the address follow a lone click at once and a burst when it
       rests: neither is worth thirty changes a second under a held key */
    let settleTimer = null;
    let lastMove = -Infinity;
    function settle() {
      const pane = paneFor(current);
      if (pane) swapCover(pane.dataset.ssCover);
      // the address follows, so a refresh or a shared link shows the same pick;
      // replaceState neither scrolls nor stacks history entries
      window.history.replaceState(window.history.state, "", hrefFor(current, window.location.href));
    }

    function hrefFor(key, base) {
      const url = new URL(base, window.location.href);
      url.searchParams.set(param, key);
      return url.href;
    }

    function select(key, reveal) {
      const at = order.indexOf(key);
      if (at < 0 || key === current) return;
      const had = document.activeElement;
      const role = had && root.contains(had) ? had.dataset.ssRole : null;
      const kinds = (k) => swaps.filter((el) => el.dataset.ssFor === k).map((el) => el.dataset.ssKind);
      const before = kinds(current);
      const after = kinds(key);
      current = key;
      const group = items[at].dataset.ssIn;
      moveRows(rows, (settled) => {
        rows.forEach((el) => {
          if (el.dataset.ssFor) el.hidden = el.dataset.ssFor !== key;
          if (el.dataset.ssIn) el.hidden = el.dataset.ssIn !== group;
          if (el.dataset.ssGroup) {
            const open = el.dataset.ssGroup === group;
            el.classList.toggle("open", open);
            el.setAttribute("aria-expanded", open ? "true" : "false");
          }
        });
        items.forEach((el) => {
          const on = el.dataset.ssItem === key;
          el.classList.toggle("exp", on);
          if (on) el.setAttribute("aria-current", "true");
          else el.removeAttribute("aria-current");
        });
        if (settled) settled();
        // while nothing is offset: scroll to where the row will be, not is
        if (reveal) items[at].scrollIntoView({ block: "nearest" });
      });
      swaps.forEach((el) => {
        const show = el.dataset.ssFor === key;
        const kind = el.dataset.ssKind;
        if (kind) swap(el, show, 0, before.includes(kind) && after.includes(kind) ? 0 : SS.button);
        else if (still.matches) swap(el, show, 0, SS.button);
        else swap(el, show, SS.paneX, SS.pane);
      });
      root.querySelectorAll("[data-ss-pos]").forEach((el) => { el.textContent = String(at + 1); });
      root.querySelectorAll("a[data-ss-next]").forEach((el) => {
        el.href = hrefFor(order[(at + 1) % order.length], el.href);
      });
      root.dispatchEvent(new CustomEvent("ss-select", { detail: { key } }));
      const gap = performance.now() - lastMove;
      lastMove += gap;
      clearTimeout(settleTimer);
      if (gap > SS.settle) settle();
      else settleTimer = setTimeout(settle, SS.settle);
      // a control that just got hidden (queue) hands focus to its twin
      if (had && had.closest("[hidden]") && root.contains(had)) {
        const twin = role && root.querySelector(`[data-ss-for="${CSS.escape(key)}"] [data-ss-role="${role}"]`);
        (twin || items[at]).focus({ preventScroll: true });
      }
    }

    const step = (by) => order[(order.indexOf(current) + by + order.length) % order.length];
    const CONTROL = "[data-ss-pick], [data-ss-next]";
    const target = (ctl) => ("ssNext" in ctl.dataset ? step(1) : ctl.dataset.ssPick);

    root.addEventListener("click", (ev) => {
      const ctl = ev.target.closest(CONTROL);
      if (!ctl || !root.contains(ctl)) return;
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      ev.preventDefault();
      select(target(ctl));
    });
    // the list was sorted: arrow keys and "next" follow what is on screen
    root.addEventListener("ss-reorder", () => {
      rows = Array.from(list.children);
      items.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_PRECEDING ? 1 : -1));
      order = items.map((el) => el.dataset.ssItem);
    });
    // the first cover is already up: only its live blur is replaced
    const first = paneFor(current);
    if (first) {
      cover(first.dataset.ssCover).then((ready) => {
        const bg = root.querySelector("[data-ss-bg]");
        if (ready && bg && !bg.dataset.ssUrl) paint(bg, first.dataset.ssCover, ready);
      });
    }
    // pointing at a pick fetches its cover, so the fade can start with the rest
    root.addEventListener("pointerover", (ev) => {
      const ctl = ev.target.closest(CONTROL);
      const key = ctl && root.contains(ctl) ? target(ctl) : null;
      const pane = key ? paneFor(key) : null;
      if (pane) cover(pane.dataset.ssCover);
    });
    if (list) {
      list.addEventListener("keydown", (ev) => {
        if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
        ev.preventDefault();
        select(step(ev.key === "ArrowDown" ? 1 : -1), true);
        items[order.indexOf(current)].focus({ preventScroll: true });
      });
    }
  }

  /* ----------------------------------------------------------- map page -- */

  /* AccuracyCircle.cs: the ring fills over 3000 ms OutPow10 (:49, :269), the
     rank text fades in over 200 OutQuint (RankText.cs:117) */
  const RESULT = { roll: 3000, letter: 200, letterY: -20 };
  const outPow10 = (t) => 1 - Math.pow(1 - t, 10);

  /* The results panel: ring, number and counts are shared by all runs and roll
     from whatever they show now to the picked run. */
  function resultPanel(box, root) {
    const { still } = makeMotion();
    const arc = box.querySelector("[data-roll-arc]");
    const notch = box.querySelector("[data-lz]");
    const rolls = Array.from(root.querySelectorAll("[data-roll]"));
    const shown = {};
    rolls.forEach((el) => { shown[el.dataset.roll] = Number(el.textContent) || 0; });
    let frame = null;

    function draw(run, done) {
      rolls.forEach((el) => {
        const k = el.dataset.roll;
        if (done && (run[k] === null || run[k] === undefined)) el.textContent = "\u2013";
        else el.textContent = shown[k].toFixed(Number(el.dataset.digits || 0));
      });
      arc.setAttribute("stroke-dasharray", `${shown.acc.toFixed(3)} 200`);
    }

    function letter(run) {
      const olds = Array.from(box.querySelectorAll("[data-letter]"));
      const top = olds[olds.length - 1];
      if (top.textContent === run.letter && top.className === run.cls) return;
      const next = top.cloneNode(false);
      next.textContent = run.letter;
      next.className = run.cls;
      top.after(next);
      const y = still.matches ? 0 : RESULT.letterY;
      const opts = { duration: RESULT.letter, easing: OUT_QUINT, fill: "forwards" };
      next.animate([{ opacity: 0, transform: `translateY(${y}px)` }, { opacity: 1, transform: "none" }], opts);
      olds.forEach((el) => {
        const o = getComputedStyle(el).opacity;
        el.animate([{ opacity: o, transform: "none" }, { opacity: 0, transform: `translateY(${-y}px)` }], opts)
          .onfinish = () => el.remove();
      });
    }

    return function show(run) {
      const from = { ...shown };
      const start = performance.now();
      cancelAnimationFrame(frame);
      letter(run);
      notch.classList.toggle("off", run.lz === null);
      if (run.lz !== null) notch.style.setProperty("--lz", `${run.lz * 3.6}deg`);
      const tick = (now) => {
        const t = still.matches ? 1 : Math.min(1, Math.max(0, now - start) / RESULT.roll);
        const k = outPow10(t);
        Object.keys(shown).forEach((n) => { shown[n] = from[n] + ((run[n] || 0) - from[n]) * k; });
        draw(run, t === 1);
        if (t < 1) frame = requestAnimationFrame(tick);
      };
      tick(start);
    };
  }

  function initResult(root) {
    const box = document.getElementById("result");
    if (!box) return;
    const { still } = makeMotion();
    const show = resultPanel(box, root);
    const mark = document.querySelector(".pg-mark");
    const dock = root.querySelector(".r-dock");
    let picked = false;
    let away = false;

    /* the picked run stays in sight: its line rises while the panel is away */
    function dockUp() {
      if (!dock) return;
      const up = picked && away && !box.hidden;
      dock.classList.toggle("up", up);
      dock.inert = !up;
    }
    if (dock) {
      new IntersectionObserver((seen) => {
        away = !seen[seen.length - 1].isIntersecting;
        dockUp();
      }, { rootMargin: "-90px 0px 0px" }).observe(box);
      dock.querySelector("[data-dock-top]").addEventListener("click", (ev) => {
        ev.preventDefault();
        window.scrollTo({ top: 0, behavior: still.matches ? "auto" : "smooth" });
      });
    }

    root.addEventListener("ss-select", (ev) => {
      const key = CSS.escape(ev.detail.key);
      const run = JSON.parse(root.querySelector(`[data-ss-item="${key}"]`).dataset.run);
      show(run);
      if (dock) {
        picked = true;
        dock.querySelector("[data-dock-no]").textContent = run.no;
        const rank = dock.querySelector("[data-dock-rank]");
        rank.textContent = run.letter;
        rank.className = `rank ${run.cls}${run.est ? " est" : ""}`;
        dock.querySelector("[data-dock-open]").href = `/run/${encodeURIComponent(ev.detail.key)}`;
        dockUp();
      }
      if (mark) {
        const dot = root.querySelector(`.progress-plot [data-ss-pick="${key}"] .dot`);
        mark.style.opacity = dot ? 1 : 0;
        if (dot) {
          mark.style.left = dot.getAttribute("cx");
          mark.style.top = `${dot.getAttribute("cy")}px`;
        }
      }
    });
  }

  /* Tabs that change the page in place: panels of both tabs glide to their new
     spot, new ones come out from under the one above, the rest slide off. */
  function initTabs() {
    const strip = document.querySelector("[data-tabs]");
    if (!strip) return;
    const links = Array.from(strip.querySelectorAll("[data-tab]"));
    const bar = strip.querySelector(".tab-bar");
    const { still, moveRows } = makeMotion();
    const map = document.querySelector("[data-at]");
    let folding = null;
    let current = (links.find((a) => a.hasAttribute("aria-current")) || links[0]).dataset.tab;

    function underline() {
      const a = links.find((el) => el.dataset.tab === current);
      bar.style.left = `${a.offsetLeft}px`;
      bar.style.width = `${a.offsetWidth}px`;
    }
    function show(tab) {
      if (tab === current || !links.some((a) => a.dataset.tab === tab)) return;
      current = tab;
      links.forEach((a) => {
        if (a.dataset.tab === tab) a.setAttribute("aria-current", "true");
        else a.removeAttribute("aria-current");
      });
      underline();
      const list = map.querySelector("#attempts .tscroll");
      const height = list ? list.offsetHeight : 0;
      if (folding) {
        folding.cancel();
        folding = null;
        list.classList.remove("folding");
      }
      // read now: sorting replaces what is in a panel, never the panel
      moveRows(Array.from(document.querySelectorAll("[data-tab-in]")), (settled) => {
        document.querySelectorAll("[data-tab-in]").forEach((el) => {
          el.hidden = !el.dataset.tabIn.split(" ").includes(tab);
        });
        map.dataset.at = tab;
        if (settled) settled();
      });
      if (list) fold(list, height);
      const url = new URL(window.location.href);
      url.searchParams.set(strip.dataset.tabs, tab);
      url.hash = "";
      window.history.replaceState(window.history.state, "", url.href);
    }
    /* the attempts list opens to all rows and closes to the short list, from the
       height it has now (Panel.cs:34, 400 ms OutQuint) */
    function fold(list, from) {
      const to = list.offsetHeight;
      if (!from || !to || from === to || still.matches) return;
      list.classList.add("folding");  // every row stays drawn until it is covered
      const anim = list.animate([{ height: `${from}px` }, { height: `${to}px` }], { duration: SS.row, easing: OUT_QUINT });
      folding = anim;
      anim.onfinish = () => {
        folding = null;
        list.classList.remove("folding");
      };
    }
    // an address like #annotations points into a panel: open the tab it is on
    function reveal() {
      const id = window.location.hash.slice(1);
      const el = id && document.getElementById(id);
      const panel = el && el.closest("[data-tab-in]");
      if (!panel) return;
      if (panel.hidden) show(panel.dataset.tabIn.split(" ")[0]);
      panel.scrollIntoView();
    }

    document.addEventListener("click", (ev) => {
      const a = ev.target.closest("[data-tab], [data-tab-go]");
      if (!a || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      ev.preventDefault();
      show(a.dataset.tab || a.dataset.tabGo);
      if (a.dataset.tabGo) {
        const link = links.find((el) => el.dataset.tab === current);
        link.focus({ preventScroll: true });
        strip.scrollIntoView({ block: "nearest" });
      }
    });
    strip.classList.add("slid");
    underline();
    requestAnimationFrame(() => strip.classList.add("ready"));
    // fonts and counts change the widths
    if ("ResizeObserver" in window) {
      const watch = new ResizeObserver(underline);
      links.forEach((a) => watch.observe(a));
    }
    window.addEventListener("resize", underline);
    window.addEventListener("hashchange", reveal);
    reveal();
  }

  /* Sorting and notes answer with the list as it should be. Rows that are
     already on the page keep their element and glide to their new place. */
  function initLiveLists(root) {
    const { moveRows, play, still } = makeMotion();

    function sorted(ev, table) {
      const doc = new DOMParser().parseFromString(ev.detail.serverResponse, "text/html");
      const body = table.tBodies[0];
      const mine = new Map(Array.from(body.querySelectorAll("[data-ss-item]"))
        .map((a) => [a.dataset.ssItem, a.closest("tr")]));
      const want = Array.from(doc.querySelectorAll("[data-ss-item]")).map((a) => a.dataset.ssItem);
      if (want.length !== mine.size || !want.every((k) => mine.has(k))) return;  // htmx swaps it all
      ev.detail.shouldSwap = false;
      const focus = document.activeElement && document.activeElement.dataset.sort;
      table.tHead.replaceWith(document.importNode(doc.querySelector(".lb thead"), true));
      window.htmx.process(table.tHead);
      if (focus) table.tHead.querySelector(`[data-sort="${focus}"]`).focus({ preventScroll: true });
      moveRows(Array.from(body.rows), () => body.append(...want.map((k) => mine.get(k))));
      root.dispatchEvent(new CustomEvent("ss-reorder"));
      const by = table.tHead.querySelector("[aria-sort] [data-sort]");
      const url = new URL(window.location.href);
      url.searchParams.set("sort", by ? by.dataset.sort : "played_at");
      window.history.replaceState(window.history.state, "", url.href);
    }

    const tops = (list) => new Map(Array.from(list.querySelectorAll("[data-note]:not(.ss-out)"))
      .map((el) => [el.dataset.note, { el, top: el.offsetTop, width: el.offsetWidth }]));
    let before = null;
    document.body.addEventListener("htmx:beforeSwap", (ev) => {
      const target = ev.detail.target;
      if (ev.detail.xhr.status >= 400) return;
      const table = target.id === "attempts" && target.querySelector(".lb");
      if (table) sorted(ev, table);
      if (target.id === "note-list") before = tops(target);
    });
    document.body.addEventListener("htmx:afterSwap", () => {
      const list = document.getElementById("note-list");
      if (!before || !list) return;
      const was = before;
      const now = tops(list);
      before = null;
      now.forEach(({ el, top }, id) => {
        const old = was.get(id);
        const y = old && !still.matches ? old.top - top : 0;
        if (old && !y) return;
        play(el, [{ opacity: old ? 1 : 0, transform: `translateY(${y}px)` }, { opacity: 1, transform: "none" }],
             { duration: SS.row, easing: OUT_QUINT });
      });
      was.forEach(({ el, top, width }, id) => {
        if (now.has(id)) return;
        const ghost = el.cloneNode(true);
        ghost.removeAttribute("data-note");
        ghost.classList.add("ss-out");
        ghost.inert = true;
        Object.assign(ghost.style, { top: `${top}px`, width: `${width}px` });
        (list.querySelector(".notes") || list).append(ghost);
        const x = still.matches ? 0 : SS.rowOutX;
        ghost.animate([{ opacity: 1 }, { opacity: 0, transform: `translateX(${x}px)` }],
                      { duration: SS.rowOut, easing: OUT_QUINT, fill: "forwards" }).onfinish = () => ghost.remove();
      });
    });
    const form = root.querySelector("[data-live-form]");
    if (!form) return;
    form.addEventListener("htmx:afterRequest", (ev) => {
      if (ev.target !== form) return;
      const xhr = ev.detail.xhr;
      const msg = form.querySelector(".form-msg");
      msg.textContent = ev.detail.successful ? "" : (xhr.status === 400
        ? "Not saved: check the time, like 2:14.312." : "Not saved: the server did not answer.");
      if (ev.detail.successful) form.reset();
    });
  }

  /* --------------------------------------------------------------- init -- */

  document.addEventListener("DOMContentLoaded", () => {
    initRail();
    initPickers();
    initScope();
    document.querySelectorAll("[data-ss]").forEach(initSongSelect);
    initTabs();
    const map = document.querySelector("article.map");
    if (map) {
      initResult(map);
      initLiveLists(map);
    }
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
