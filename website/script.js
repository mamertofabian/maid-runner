(() => {
  document.body.classList.replace("no-js", "js");

  const toggle = document.querySelector("[data-nav-toggle]");
  const navigation = document.querySelector("#primary-navigation");

  if (!toggle || !navigation) {
    return;
  }

  const closeNavigation = (restoreFocus = false) => {
    toggle.setAttribute("aria-expanded", "false");
    navigation.classList.remove("is-open");
    if (restoreFocus) {
      toggle.focus();
    }
  };

  toggle.addEventListener("click", () => {
    const isOpen = toggle.getAttribute("aria-expanded") === "true";
    toggle.setAttribute("aria-expanded", String(!isOpen));
    navigation.classList.toggle("is-open", !isOpen);
  });

  navigation.querySelectorAll("a").forEach((link) => {
    link.addEventListener("click", () => closeNavigation(true));
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || toggle.getAttribute("aria-expanded") !== "true") {
      return;
    }

    closeNavigation();
    toggle.focus();
  });
})();

(() => {
  const section = document.querySelector("#quickstart");
  if (!section) {
    return;
  }

  const tabs = [...section.querySelectorAll('[role="tab"]')];
  const status = section.querySelector("[data-copy-status]");

  const report = (message, failed) => {
    status.textContent = message;
    status.classList.toggle("is-error", failed);
  };

  // Panels only become tab panels once tabs exist; without JavaScript they
  // stay plain stacked sections.
  tabs.forEach((tab) => {
    const panel = document.getElementById(tab.getAttribute("aria-controls"));
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tab.id);
    panel.tabIndex = 0;
  });

  const selectTab = (tab, moveFocus = false) => {
    if (tab.getAttribute("aria-selected") !== "true") {
      report("", false);
    }
    tabs.forEach((candidate) => {
      const selected = candidate === tab;
      candidate.setAttribute("aria-selected", String(selected));
      candidate.tabIndex = selected ? 0 : -1;
      document.getElementById(candidate.getAttribute("aria-controls")).hidden = !selected;
    });
    if (moveFocus) {
      tab.focus();
    }
  };

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (event) => {
      const last = tabs.length - 1;
      const target = {
        ArrowRight: index === last ? 0 : index + 1,
        ArrowLeft: index === 0 ? last : index - 1,
        Home: 0,
        End: last,
      }[event.key];
      if (target === undefined) {
        return;
      }
      event.preventDefault();
      selectTab(tabs[target], true);
    });
  });

  if (tabs.length) {
    // navigator.platform and userAgentData ignore user-agent overrides; the
    // user agent string is the one signal every browser reports consistently.
    const windowsTab = section.querySelector('[role="tab"][data-platform="windows"]');
    selectTab(/Windows/.test(navigator.userAgent) && windowsTab ? windowsTab : tabs[0]);
  }

  section.querySelectorAll("[data-copy-row]").forEach((row) => {
    const button = row.querySelector("button");
    const command = row.querySelector("[data-command]").textContent.trim();
    button.hidden = false;
    button.addEventListener("click", async () => {
      report("", false);
      try {
        if (!navigator.clipboard || !navigator.clipboard.writeText) {
          throw new Error("Clipboard API unavailable");
        }
        await navigator.clipboard.writeText(command);
        report(`Copied: ${command}`, false);
      } catch {
        report("Couldn't copy — select the command and copy it manually.", true);
      }
    });
  });
})();


(() => {
  // Benchmark charts: one shared tooltip card and series toggles.
  //
  // Every hover target carries data-tip, a JSON object the renderer writes:
  // {title, subtitle, lead: {value, label}, rows: [[label, value], ...]}.
  // The card opens at once (native title tooltips wait about a second),
  // beside the mouse pointer, above a tapped point, or above a keyboard-
  // focused run button, and always stays inside the viewport. Clicking or
  // tapping a mark pins it until a second click on it, a click elsewhere, or
  // Escape. Legend buttons below each plot hide and show the .bench-mark
  // elements whose data-{attr} matches; double-click shows only that series.
  const charts = [...document.querySelectorAll(".bench-chart[data-chart]")];
  if (!charts.length) {
    return;
  }

  const MARK = "[data-tip]";
  const PINNABLE = "[data-tip]:not([data-toggle-attr])";
  const isHidden = (element) => element.classList.contains("is-filtered");
  // A row whose series marks are all hidden (a published row with both
  // markers off) has nothing left to describe.
  const isSuppressed = (element) => {
    if (isHidden(element)) {
      return true;
    }
    const inner = [...element.querySelectorAll(".bench-mark")];
    return inner.length > 0 && inner.every(isHidden);
  };
  const offScreen = (element) => {
    const box = element.getBoundingClientRect();
    return (
      box.bottom < 0 ||
      box.right < 0 ||
      box.top > window.innerHeight ||
      box.left > document.documentElement.clientWidth
    );
  };
  const ownerChart = (element) => element && element.closest(".bench-chart[data-chart]");

  const tip = document.createElement("div");
  tip.className = "bench-tooltip";
  tip.id = "bench-tooltip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.append(tip);

  const create = (tag, className, text) => {
    const element = document.createElement(tag);
    element.className = className;
    if (text !== undefined) {
      element.textContent = text;
    }
    return element;
  };

  const readTip = (owner) => {
    try {
      return JSON.parse(owner.dataset.tip);
    } catch (error) {
      console.error("Benchmarks chart: unreadable data-tip", owner, error);
      return null;
    }
  };

  // Content is built with textContent only: snapshot text is never markup.
  const fill = (owner, data) => {
    const heading = create("div", "bench-tooltip-heading");
    heading.append(
      create("p", "bench-tooltip-title", data.title),
      create("p", "bench-tooltip-subtitle", data.subtitle),
    );
    const head = create("div", "bench-tooltip-head");
    head.append(create("span", "bench-tooltip-swatch"), heading);
    const lead = create("p", "bench-tooltip-lead");
    lead.append(
      create("span", "bench-tooltip-lead-value", data.lead.value),
      create("span", "bench-tooltip-lead-label", data.lead.label),
    );
    const rows = create("dl", "bench-tooltip-rows");
    data.rows.forEach(([label, value]) => {
      const row = create("div", "bench-tooltip-row");
      row.append(create("dt", "", label), create("dd", "", value));
      rows.append(row);
    });
    tip.replaceChildren(head, lead, rows);
    const family = owner.dataset.family || "";
    tip.dataset.family = family;
    tip.dataset.tone = owner.dataset.baseline === "pass" ? "muted" : "";
  };

  const clamp = (value, low, high) => Math.min(Math.max(value, low), Math.max(low, high));

  // Mouse: below-right of the pointer, flipping when it would leave the
  // viewport, so the card never sits under the pointer. Touch and focus:
  // centred above the point (a finger covers what is below), else below.
  const place = (x, y, above) => {
    const margin = 12;
    const gap = 16;
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    const viewportWidth = document.documentElement.clientWidth;
    const viewportHeight = window.innerHeight;
    let left;
    let top;
    if (above) {
      left = x - width / 2;
      top = y - height - gap;
      if (top < margin) {
        top = y + gap;
      }
    } else {
      left = x + gap;
      top = y + gap;
      if (left + width > viewportWidth - margin) {
        left = x - gap - width;
      }
      if (top + height > viewportHeight - margin) {
        top = y - gap - height;
      }
    }
    tip.style.left = `${clamp(left, margin, viewportWidth - margin - width)}px`;
    tip.style.top = `${clamp(top, margin, viewportHeight - margin - height)}px`;
  };

  let hover = null; // {owner, x, y} for the mouse
  let focused = null; // a run button with visible keyboard focus
  let pin = null; // {owner, dx, dy}: the point relative to the owner's box
  let shown = null;

  const current = () => {
    if (hover) {
      return { owner: hover.owner, x: hover.x, y: hover.y, above: false };
    }
    if (focused) {
      const box = focused.getBoundingClientRect();
      return { owner: focused, x: box.left + box.width / 2, y: box.top, above: true };
    }
    if (pin) {
      const box = pin.owner.getBoundingClientRect();
      return { owner: pin.owner, x: box.left + pin.dx, y: box.top + pin.dy, above: true };
    }
    return null;
  };

  const highlight = (owner) => {
    charts.forEach((chart) => {
      const mine = ownerChart(owner) === chart ? owner : null;
      // A hidden run's label still shows its card, but highlighting a line
      // that is not drawn would only dim every other line.
      const line = mine && mine.dataset.runId
        ? chart.querySelector(`.bench-line[data-run-id="${CSS.escape(mine.dataset.runId)}"]`)
        : null;
      const runId = line && !isHidden(line) && chart.dataset.chart === "criteria"
        ? mine.dataset.runId
        : null;
      if (runId) {
        chart.dataset.activeRun = runId;
      } else {
        delete chart.dataset.activeRun;
      }
      chart.querySelectorAll(".bench-line, .bench-vertex").forEach((mark) => {
        mark.classList.toggle("is-active", !!runId && mark.dataset.runId === runId);
      });
      chart.querySelectorAll(".bench-run-toggle").forEach((toggle) => {
        toggle.classList.toggle("is-previewed", !!runId && toggle.dataset.runId === runId);
      });
      const hovered = mine && chart.dataset.chart !== "criteria" ? mine : null;
      chart.classList.toggle("has-hover", !!hovered);
      chart.querySelectorAll(".is-hovered").forEach((mark) => {
        if (mark !== hovered) {
          mark.classList.remove("is-hovered");
        }
      });
      if (hovered) {
        hovered.classList.add("is-hovered");
      }
    });
  };

  const close = () => {
    if (shown) {
      shown.removeAttribute("aria-describedby");
    }
    shown = null;
    tip.hidden = true;
    highlight(null);
  };

  const render = () => {
    let next = current();
    // A pinned card whose mark has scrolled away, or been hidden, closes.
    if (next && pin && next.owner === pin.owner
        && (isSuppressed(pin.owner) || offScreen(pin.owner))) {
      pin = null;
      next = current();
    }
    // A pinned point scrolled out of the criteria chart's sideways region
    // is no longer visible either.
    const region = next && next.owner.closest(".bench-parallel-scroll");
    const clipped = region && (() => {
      const box = region.getBoundingClientRect();
      return next.x < box.left || next.x > box.right;
    })();
    if (clipped && pin && next.owner === pin.owner) {
      pin = null;
      next = current();
    }
    if (!next || isSuppressed(next.owner) || offScreen(next.owner)) {
      close();
      return;
    }
    if (next.owner !== shown) {
      const data = readTip(next.owner);
      if (!data) {
        close();
        return;
      }
      if (shown) {
        shown.removeAttribute("aria-describedby");
      }
      fill(next.owner, data);
      tip.scrollTop = 0;
      shown = next.owner;
      shown.setAttribute("aria-describedby", tip.id);
      // Restart the entrance animation for a new owner.
      tip.hidden = true;
      void tip.offsetWidth;
    }
    tip.hidden = false;
    place(next.x, next.y, next.above);
    tip.toggleAttribute("data-scrollable", tip.scrollHeight > tip.clientHeight &&
      (pin?.owner === next.owner || focused === next.owner));
    highlight(next.owner);
  };

  const markAt = (target) => {
    const mark = target instanceof Element ? target.closest(MARK) : null;
    return mark && ownerChart(mark) && !isSuppressed(mark) ? mark : null;
  };

  let pointer = null; // last mouse position, for re-checking after scrolls
  document.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") {
      return;
    }
    pointer = { x: event.clientX, y: event.clientY };
    const owner = markAt(event.target);
    if (!owner && !hover) {
      return; // nothing under the pointer before or now: nothing changes
    }
    if (owner && hover && owner === hover.owner && shown === owner) {
      hover = { owner, ...pointer };
      place(pointer.x, pointer.y, false); // same mark: only follow the pointer
      return;
    }
    hover = owner ? { owner, ...pointer } : null;
    render();
  });
  document.documentElement.addEventListener("pointerleave", () => {
    pointer = null;
    hover = null;
    render();
  });

  let pointerType = "mouse";
  document.addEventListener("pointerdown", (event) => {
    pointerType = event.pointerType;
  });

  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (target && tip.contains(target)) return;
    const owner = target && target.closest(PINNABLE);
    if (owner && ownerChart(owner) && !isSuppressed(owner)) {
      const samePin = pin && (pin.owner === owner || (owner.dataset.runId
        && ownerChart(pin.owner) === ownerChart(owner)
        && pin.owner.dataset.runId === owner.dataset.runId));
      if (samePin) {
        pin = null;
      } else {
        const box = owner.getBoundingClientRect();
        pin = { owner, dx: event.clientX - box.left, dy: event.clientY - box.top };
      }
      if (pointerType === "touch") {
        hover = null;
      }
    } else {
      const control = target && target.closest("[data-toggle-attr], .bench-show-all, .bench-preset");
      // Toggles in the pinned mark's own chart keep the pin; anything else,
      // including a toggle in another chart, releases it.
      if (!control || (pin && ownerChart(pin.owner) !== ownerChart(control))) {
        pin = null;
      }
      if (pointerType === "touch") {
        hover = null;
      }
    }
    render();
  });

  document.addEventListener("focusin", (event) => {
    const owner = event.target instanceof Element ? event.target : null;
    if (owner && owner.matches(MARK) && ownerChart(owner) && owner.matches(":focus-visible")) {
      // A stationary pointer should not override the newly focused point.
      hover = null;
      pointer = null;
      focused = owner;
      render();
    }
  });
  document.addEventListener("focusout", (event) => {
    if (event.target === focused) {
      focused = null;
      render();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (shown && focused === shown && tip.hasAttribute("data-scrollable") &&
        (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      tip.scrollTop += event.key === "ArrowDown" ? 40 : -40;
      return;
    }
    if (event.key === "Escape" && (shown || pin)) {
      hover = null;
      focused = null;
      pin = null;
      render();
    }
  });

  // A scrolled page moves the marks under a still pointer: re-read what is
  // under it now, and keep a pinned card attached to its mark.
  const reposition = () => {
    if (hover && pointer) {
      const owner = markAt(document.elementFromPoint(pointer.x, pointer.y));
      hover = owner ? { owner, ...pointer } : null;
    }
    render();
  };
  window.addEventListener("scroll", reposition, { passive: true });
  window.addEventListener("resize", reposition);
  document.querySelectorAll(".bench-parallel-scroll").forEach((region) => {
    region.addEventListener("scroll", reposition, { passive: true });
  });

  charts.forEach((chart) => {
    const marks = [...chart.querySelectorAll(".bench-mark")];
    const toggles = [...chart.querySelectorAll("[data-toggle-attr]")];
    const showAll = chart.querySelector(".bench-show-all");
    // Each preset lists the runs it shows; the page computes the lists.
    const presets = new Map(
      [...chart.querySelectorAll(".bench-preset")].map((preset) => [
        preset,
        new Set(JSON.parse(preset.dataset.presetRuns)),
      ]),
    );
    const runIds = new Set(marks.map((mark) => mark.dataset.runId));
    const controlled = new Map(
      toggles.map((toggle) => [
        toggle,
        marks.filter(
          (mark) =>
            mark.getAttribute(`data-${toggle.dataset.toggleAttr}`) === toggle.dataset.toggleValue,
        ),
      ]),
    );

    const setHidden = (mark, hidden) => {
      if (isHidden(mark) === hidden) {
        return;
      }
      mark.classList.toggle("is-filtered", hidden);
      mark.classList.remove("is-revealing");
      if (!hidden) {
        void mark.getBoundingClientRect(); // restart a fade that was cut short
        mark.classList.add("is-revealing");
      }
    };

    const sync = () => {
      toggles.forEach((toggle) => {
        const own = controlled.get(toggle);
        const off = own.filter(isHidden).length;
        const state = off === 0 ? "true" : off === own.length ? "false" : "mixed";
        toggle.setAttribute("aria-pressed", state);
      });
      const shownRuns = new Set(
        marks.filter((mark) => !isHidden(mark)).map((mark) => mark.dataset.runId),
      );
      presets.forEach((runs, preset) => {
        // Pressed only while the lines on screen are exactly this preset's.
        const matches = [...runIds].every((runId) => runs.has(runId) === shownRuns.has(runId));
        preset.setAttribute("aria-pressed", matches ? "true" : "false");
      });
      const anyHidden = marks.some(isHidden);
      if (showAll) {
        showAll.hidden = !anyHidden;
      }
      chart.toggleAttribute("data-empty", marks.length > 0 && marks.every(isHidden));
      render();
    };

    toggles.forEach((toggle) => {
      toggle.disabled = false;
      toggle.addEventListener("click", () => {
        const own = controlled.get(toggle);
        const allShown = own.every((mark) => !isHidden(mark));
        own.forEach((mark) => setHidden(mark, allShown));
        sync();
      });
      toggle.addEventListener("dblclick", (event) => {
        event.preventDefault();
        const own = new Set(controlled.get(toggle));
        marks.forEach((mark) => setHidden(mark, !own.has(mark)));
        sync();
      });
    });

    presets.forEach((runs, preset) => {
      preset.disabled = false;
      preset.addEventListener("click", () => {
        marks.forEach((mark) => setHidden(mark, !runs.has(mark.dataset.runId)));
        sync();
      });
    });

    if (showAll) {
      showAll.addEventListener("click", () => {
        marks.forEach((mark) => setHidden(mark, false));
        sync();
        if (toggles.length) {
          toggles[0].focus();
        }
      });
    }

    chart.addEventListener("animationend", (event) => {
      event.target.classList.remove("is-revealing");
    });

    sync();
  });
})();

(() => {
  const table = document.querySelector('table[data-table="completed"]');
  if (!table) return;

  const form = table.closest("section").querySelector(".bench-table-controls");
  const { search, family, effort } = form.elements;
  const status = form.querySelector('[role="status"]');
  const body = table.tBodies[0];
  const headers = [...table.tHead.rows[0].cells];
  const labels = headers.map(header => header.textContent.trim());
  const rows = [...body.rows].map(row => {
    const fields = [...row.cells].map(cell => cell.textContent.trim().toLowerCase());
    const numbers = JSON.parse(row.dataset.numbers);
    return {
      row,
      searchText: fields.join(" "),
      values: labels.map((label, index) => Object.hasOwn(numbers, label) ? numbers[label] : fields[index]),
    };
  });
  const highFirst = new Set(["Composite /100", "Acceptance", "Robustness", "Hidden total"]);
  const defaultColumn = labels.indexOf("Hidden total");
  let sortColumn = defaultColumn;
  let ascending = false;

  function filterRows() {
    const query = search.value.trim().toLowerCase();
    let count = 0;
    for (const { row, searchText } of rows) {
      row.hidden = !searchText.includes(query)
        || (family.value !== "" && row.dataset.family !== family.value)
        || (effort.value !== "" && row.dataset.effort !== effort.value);
      if (!row.hidden) count++;
    }
    status.textContent = count ? `Showing ${count} of ${rows.length} runs` : "No matching runs";
  }

  function sortBy(column) {
    ascending = column === sortColumn ? !ascending : !highFirst.has(labels[column]);
    headers[sortColumn].removeAttribute("aria-sort");
    sortColumn = column;
    headers[column].setAttribute("aria-sort", ascending ? "ascending" : "descending");
    const sorted = [...rows].sort((a, b) => {
      const left = a.values[column];
      const right = b.values[column];
      if (left === right) return 0;
      if (left === null) return 1;
      if (right === null) return -1;
      return (left < right ? -1 : 1) * (ascending ? 1 : -1);
    });
    body.append(...sorted.map(entry => entry.row));
  }

  headers.forEach((header, column) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = labels[column];
    const indicator = document.createElement("span");
    indicator.className = "bench-sort-icon";
    indicator.setAttribute("aria-hidden", "true");
    button.append(indicator);
    button.addEventListener("click", () => sortBy(column));
    header.replaceChildren(button);
  });
  headers[defaultColumn].setAttribute("aria-sort", "descending");
  search.addEventListener("input", filterRows);
  family.addEventListener("change", filterRows);
  effort.addEventListener("change", filterRows);
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("reset", event => {
    event.preventDefault();
    search.value = family.value = effort.value = "";
    headers[sortColumn].removeAttribute("aria-sort");
    sortColumn = defaultColumn;
    ascending = false;
    headers[defaultColumn].setAttribute("aria-sort", "descending");
    body.append(...rows.map(entry => entry.row));
    filterRows();
  });
  filterRows();
  form.hidden = false;
})();
