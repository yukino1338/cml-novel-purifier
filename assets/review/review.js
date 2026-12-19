/* cml-review-template:__CML_REVIEW_TEMPLATE_VERSION__ */
(() => {
  "use strict";

  const VERDICTS = new Set(["delete", "keep", "uncertain"]);
  const REASONS = new Set([
    "external_ad_block", "narrative_text", "mixed_keep", "insufficient_context",
    "inconsistent_occurrences", "segment_boundary_wrong", "custom",
  ]);
  const REASON_LABELS = {
    external_ad_block: "外部广告块", narrative_text: "剧情正文", mixed_keep: "混合内容需保留",
    insufficient_context: "上下文不足", inconsistent_occurrences: "多处内容不一致",
    segment_boundary_wrong: "子段边界不正确", custom: "其他原因",
  };
  const VERDICT_LABELS = {delete: "删除", keep: "保留", uncertain: "暂不判断"};
  const FORMAL_LABELS = {delete: "删除", keep: "保留", uncertain: "未决"};
  const DRAFT_LABELS = {delete: "删除", keep: "保留", uncertain: "待判断"};
  const escapeHtml = (value) => String(value ?? "").replace(
    /[&<>'"]/g,
    (character) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;","\"":"&quot;"}[character]),
  );
  const jsonText = (value) => {
    if (value == null || value === "" || (Array.isArray(value) && !value.length)) return "";
    return typeof value === "string" ? value : JSON.stringify(value, null, 2);
  };

  const copyText = async (value) => {
    const text = String(value);
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return;
      } catch {
        // Local file pages commonly lack clipboard permission.
      }
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;
    area.className = "copy-fallback";
    document.body.appendChild(area);
    area.select();
    const copied = document.execCommand("copy");
    area.remove();
    if (!copied) throw new Error("copy failed");
  };

  document.addEventListener("click", async (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const copyButton = target.closest("[data-copy-command]");
    if (!copyButton) return;
    const row = copyButton.closest(".command-row");
    const command = row?.querySelector("[data-command-text]")?.textContent || "";
    const status = row?.querySelector(".copy-status");
    try {
      await copyText(command);
      if (status) status.textContent = "命令已复制。";
    } catch {
      if (status) status.textContent = "复制失败，请手动选择命令文本。";
    }
  });

  document.querySelectorAll(".exception-review").forEach((root, rootIndex) => {
    const payloadNode = root.querySelector(".review-payload");
    let payload;
    try {
      payload = JSON.parse(payloadNode?.textContent || "null");
    } catch {
      root.replaceChildren(Object.assign(document.createElement("p"), {textContent: "复核数据损坏，页面已安全停止。"}));
      return;
    }
    if (!payload || payload.review_ui_schema !== 3 || !/^[a-f0-9]{64}$/.test(payload.review_state_id)) {
      root.replaceChildren(Object.assign(document.createElement("p"), {textContent: "复核数据版本不受支持，页面已安全停止。"}));
      return;
    }

    const items = Object.entries(payload.modules || {}).flatMap(([module, value]) =>
      Array.isArray(value?.items) ? value.items.map((item) => ({...item, module})) : []
    );
    if (items.some((item) => !["agent", "user", "system", "resolved"].includes(item.owner))) {
      root.textContent = "复核责任方无效，页面已停止操作。";
      return;
    }
    const itemById = new Map(items.map((item) => [String(item.candidate_id), item]));
    const moduleInput = root.querySelector("[data-review-module]");
    const scopeInput = root.querySelector("[data-review-scope]");
    const statusInput = root.querySelector("[data-review-status]");
    const searchInput = root.querySelector("[data-review-search]");
    const countNode = root.querySelector("[data-review-count]");
    const mobileCopy = root.querySelector("[data-review-mobile-copy]");
    const copyButton = root.querySelector("[data-review-copy]");
    const selectedNode = root.querySelector("[data-review-selected]");
    const resultsNode = root.querySelector("[data-review-results]");
    const copyStatus = root.querySelector("[data-review-copy-status]");
    const copyFallback = root.querySelector("[data-review-copy-fallback]");
    const batchStatus = root.querySelector("[data-review-batch-status]");
    const batchNoteInput = root.querySelector("[data-review-batch-note]");
    const stateKey = `cml-novel-purifier:review:v3:${payload.review_state_id}`;
    const pageSize = 25;

    const humanItems = items.filter((item) => item.owner === "user").sort((left, right) =>
      (left.line_number ?? Infinity) - (right.line_number ?? Infinity)
    );
    const firstActionable = humanItems[0];
    const canDraft = (item, verdict) => item.module === "ads" && (
      item.owner === "user" || (item.owner === "resolved" && verdict === "uncertain" && payload.user_state.key === "completed")
    );
    let state = {
      schema_version: 3,
      review_state_id: payload.review_state_id,
      filters: {module: "all", scope: "review", status: "all", search: "", scroll_y: 0},
      page: 1,
      active_candidate_id: firstActionable?.candidate_id || "",
      decisions: {},
      expanded_technical_ids: [],
      checked_ids: [],
    };

    const cleanState = (candidate) => {
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) return null;
      const stateKeys = ["schema_version", "review_state_id", "filters", "page", "active_candidate_id", "decisions", "expanded_technical_ids", "checked_ids"];
      if (Object.keys(candidate).some((key) => !stateKeys.includes(key)) || stateKeys.some((key) => !(key in candidate))) return null;
      if (candidate.schema_version !== 3 || candidate.review_state_id !== payload.review_state_id) return null;
      if (!candidate.filters || typeof candidate.filters !== "object" || Array.isArray(candidate.filters)) return null;
      const filterKeys = ["module", "scope", "status", "search", "scroll_y"];
      if (Object.keys(candidate.filters).length !== filterKeys.length
          || Object.keys(candidate.filters).some((key) => !filterKeys.includes(key))) return null;
      const allowedStatuses = new Set(["all", "no-formal", "formal:uncertain", "formal:delete", "formal:keep", "draft:uncertain", "draft:delete", "draft:keep"]);
      const filters = candidate.filters;
      if (!allowedStatuses.has(filters.status) || !["all", "ads", "titles", "blocked"].includes(filters.module)
          || !["review", "all"].includes(filters.scope) || typeof filters.search !== "string"
          || filters.search.length > 200 || !Number.isFinite(filters.scroll_y) || filters.scroll_y < 0) return null;
      if (!Number.isInteger(candidate.page) || candidate.page < 1 || candidate.page > Math.max(1, Math.ceil(items.length / pageSize))) return null;
      const active = candidate.active_candidate_id;
      if (typeof active !== "string") return null;
      if (active && !itemById.has(active)) return null;
      const decisions = {};
      if (!candidate.decisions || typeof candidate.decisions !== "object" || Array.isArray(candidate.decisions)) return null;
      for (const [candidateId, decision] of Object.entries(candidate.decisions)) {
        if (!itemById.has(candidateId) || !decision || typeof decision !== "object" || Array.isArray(decision)) return null;
        const verdict = decision.verdict;
        const reasonCode = decision.reason_code;
        const note = decision.note;
        if (Object.keys(decision).some((key) => !["verdict", "reason_code", "note", "batch_group_id"].includes(key))) return null;
        if (!VERDICTS.has(verdict) || !REASONS.has(reasonCode) || typeof note !== "string" || note.length > 500) return null;
        const subject = itemById.get(candidateId);
        if (!canDraft(subject, verdict) || (verdict === "delete" && !subject.delete_allowed && !subject.segment_delete_allowed)) return null;
        if (decision.batch_group_id !== undefined && decision.batch_group_id !== subject.batch_group_id) return null;
        decisions[candidateId] = {...decision};
      }
      const cleanIds = (value) => {
        if (!Array.isArray(value)) return null;
        return new Set(value).size === value.length && value.every((candidateId) => itemById.has(candidateId)) ? value : null;
      };
      const expanded = cleanIds(candidate.expanded_technical_ids);
      const checked = cleanIds(candidate.checked_ids);
      if (!expanded || !checked) return null;
      return {
        schema_version: 3,
        review_state_id: payload.review_state_id,
        filters,
        page: candidate.page,
        active_candidate_id: active || firstActionable?.candidate_id || "",
        decisions,
        expanded_technical_ids: expanded,
        checked_ids: checked,
      };
    };

    try {
      const saved = JSON.parse(sessionStorage.getItem(stateKey) || "null");
      state = cleanState(saved) || state;
    } catch {
      // Corrupt local state is intentionally ignored.
    }

    moduleInput.value = state.filters.module;
    scopeInput.value = state.filters.scope;
    statusInput.value = state.filters.status;
    searchInput.value = state.filters.search;

    const saveState = ({preserveScroll = false} = {}) => {
      state.filters = {
        module: moduleInput.value,
        scope: scopeInput.value,
        status: statusInput.value,
        search: searchInput.value.slice(0, 200),
        scroll_y: preserveScroll ? state.filters.scroll_y : Math.max(0, window.scrollY),
      };
      root.dataset.reviewState = JSON.stringify(state);
      try {
        sessionStorage.setItem(stateKey, JSON.stringify(state));
      } catch {
        // The in-page state remains usable if browser storage is unavailable.
      }
    };

    const matchesStatus = (item) => {
      const selected = statusInput.value;
      if (selected === "all") return true;
      if (selected === "no-formal") return !item.formal_decision;
      const [source, verdict] = selected.split(":");
      return source === "formal" ? item.formal_decision === verdict : item.draft_verdict === verdict;
    };
    const filteredItems = () => {
      const keyword = searchInput.value.trim().toLocaleLowerCase("zh-CN");
      const pool = scopeInput.value === "review" ? humanItems : items;
      return pool.filter((item) => {
        if (moduleInput.value !== "all" && item.module !== moduleInput.value) return false;
        if (!matchesStatus(item)) return false;
        if (!keyword) return true;
        const haystack = [item.display_title, item.plain_reason, item.original, item.before, item.after, item.chapter?.title]
          .map((value) => String(value ?? "").toLocaleLowerCase("zh-CN")).join("\n");
        return haystack.includes(keyword);
      });
    };

    const locationText = (item) => {
      const chapter = item.chapter;
      const chapterText = chapter?.title || (Number.isInteger(chapter?.index) ? `第 ${chapter.index} 章` : "定位块");
      const line = Number.isInteger(item.line_number) ? `第 ${item.line_number} 行` : "行号未知";
      const times = Number(item.occurrence_count ?? item.anchors_count ?? 0);
      return `${chapterText} · ${line}` + (times > 1 ? ` · ${item.owner === "user" ? "选择会影响" : "共"} ${times} 处` : "");
    };

    const compactContext = (text, previous) => {
      const clean = text.trim();
      const sentences = clean.match(/[^。！？\n]+[。！？]*[”’」』]*/gu) || [clean];
      const near = previous ? sentences.at(-1).trim() : sentences[0].trim();
      if (previous) {
        const tail = Array.from(near).slice(-46).join("");
        return (tail !== clean ? "…" : "") + tail + "\n";
      }
      const head = Array.from(near).slice(0, 46).join("");
      return "\n" + head + (head !== clean ? "…" : "");
    };

    const highlightedText = (runs, {long = false, kept = false, full = false} = {}) => {
      const mark = kept ? -1 : runs.findIndex(run => run.kind === "proposed_delete");
      return runs.map((run, index) => {
        const value = escapeHtml(run.text);
        if (mark >= 0 && run.kind === "proposed_delete") return `<mark>${value}</mark>`;
        if (full || runs.length === 1) return `<span>${value}</span>`;
        let compact;
        if (long && mark >= 0) {
          // Keep the exact proposal in view. Only shorten the surrounding prose.
          const chars = Array.from(run.text);
          if (run.kind === "context") compact = "";
          else if (chars.length <= 30) return `<span>${value}</span>`;
          else compact = index < mark ? "…" + chars.slice(-30).join("") : chars.slice(0, 30).join("") + "…";
        } else if (run.kind === "context") compact = compactContext(run.text, index === 0);
        else return `<span>${value}</span>`;
        return `<span data-compact-context>${escapeHtml(compact)}</span><span data-full-context hidden>${value}</span>`;
      }).join("");
    };

    const otherProofs = (item, kept, showAfter) => {
      const anchors = item.anchors || [];
      if (anchors.length < 2) return "";
      const proofs = anchors.slice(1).map((anchor, offset) => {
        const segment = item.segment_previews?.[offset + 1];
        const before = escapeHtml(anchor.prefix);
        const after = escapeHtml(anchor.suffix);
        const runs = segment?.proof_runs || [{
          kind: item.delete_allowed || item.operation_action === "delete" || segment ? "proposed_delete" : "kept",
          text: segment?.delete_text || anchor.original,
        }];
        const location = locationText({chapter: anchor.chapter, line_number: anchor.line});
        return `<section data-proof-occurrence>
          <p class='proof-location'>${offset + 2} / ${anchors.length}　${escapeHtml(location)}</p>
          <div class='review-original' data-extra-before>${before}${highlightedText(runs, {full: true, kept})}${after}</div>
          ${showAfter ? `<div class='review-original' data-extra-after hidden>${before}${escapeHtml(segment?.after_text)}${after}</div>` : ""}
        </section>`;
      });
      return `<details class='mixed-panel'><summary>查看其余 ${proofs.length} 处的前后文</summary>${proofs.join("")}</details>`;
    };

    const technicalRows = (item) => {
      const rows = [
        ["候选追踪号", item.candidate_id], ["家族追踪号", item.cluster_id],
        ["家族签名", item.family_signature], ["精确锚点", item.anchors],
        ["判定证据", item.evidence], ["升级来源", item.promoted_from],
        ["相邻证据", item.neighbor_span], ["正式结论依据", item.formal_reason],
        ["系统建议依据", item.draft_reason], ["安全阻止项", item.delete_blockers],
      ].filter(([, value]) => jsonText(value));
      return rows.length
        ? `<dl class='evidence-list'>${rows.map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd><pre>${escapeHtml(jsonText(value))}</pre></dd>`).join("")}</dl>`
        : "<p class='empty-state'>没有额外技术信息。</p>";
    };

    const decisionFor = (item) => state.decisions[item.candidate_id] || null;
    const defaultReason = (verdict) => verdict === "delete" ? "external_ad_block" : verdict === "keep" ? "narrative_text" : "insufficient_context";
    const decisionError = (item, decision) => {
      if (!decision) return "";
      if (!canDraft(item, decision.verdict)) return "本条由当前负责方继续处理。";
      if (decision.verdict === "delete" && !item.delete_allowed && !item.segment_delete_allowed) return "当前候选不具备安全删除资格。";
      if (decision.reason_code === "segment_boundary_wrong" && decision.verdict !== "uncertain") return "子段边界不正确时必须选择暂不判断。";
      const overridesFormal = item.formal_decision && item.formal_decision !== "uncertain" && item.formal_decision !== decision.verdict;
      if ((decision.verdict === "uncertain" || overridesFormal || decision.reason_code === "custom" || decision.reason_code === "segment_boundary_wrong") && !decision.note.trim()) {
        return "此选择必须填写备注。";
      }
      return "";
    };

    const queueLabel = (item) => {
      const title = item.chapter?.title || item.display_title;
      return Number.isInteger(item.line_number) ? title + " · " + item.line_number + " 行" : title;
    };

    const renderQueue = (visible) => {
      const groups = [];
      const byGroup = new Map();
      visible.forEach((item) => {
        const key = item.review_group_id || item.candidate_id;
        if (!byGroup.has(key)) {
          const label = item.family_label?.startsWith("domain:") ? "站外访问提示" : item.family_label || "候选";
          const group = {id: key, label, items: []};
          byGroup.set(key, group);
          groups.push(group);
        }
        byGroup.get(key).items.push(item);
      });
      return groups.map((group) => `
        <section class='queue-group' aria-label='${escapeHtml(group.label)}'>
          ${group.items.length > 1 && groups.length > 1 ? `<div class='queue-group-head'><span>${escapeHtml(group.label)} · ${group.items.length} 项</span></div>` : ""}
          <ol>${group.items.map((item) => {
            const decision = decisionFor(item);
            const active = item.candidate_id === state.active_candidate_id;
            return `<li class='queue-item${active ? " is-active" : ""}' data-queue-candidate='${escapeHtml(item.candidate_id)}'>
              <label class='queue-check'><input type='checkbox' data-review-check='${escapeHtml(item.candidate_id)}' ${state.checked_ids.includes(item.candidate_id) ? "checked" : ""}><span class='sr-only'>勾选候选 ${escapeHtml(item.display_index)}</span></label>
              <button type='button' class='queue-open' data-review-open='${escapeHtml(item.candidate_id)}' ${active ? "aria-current='true'" : ""}>
                <b>${escapeHtml(queueLabel(item))}</b>
                <span>${escapeHtml(String(item.original || item.display_title).trim().slice(0, 64))}</span>
                <small data-queue-decision>${queueStatus(item, decision)}</small>
              </button>
            </li>`;
          }).join("")}</ol>
        </section>`).join("");
    };

    const renderActive = (item) => {
      if (!item) return "<section class='review-current empty-state'>这里没有需要你判断的内容。</section>";
      const decision = decisionFor(item);
      const original = String(item.original ?? "");
      const isLong = original.length > 260 || original.split("\n").length > 7;
      const runs = Array.isArray(item.proof_runs) ? item.proof_runs : [{kind: "kept", text: original}];
      const hasContext = runs.length > 1 && runs.some((run) => run.kind === "context");
      const textId = `review-text-${rootIndex}-${item.display_index}`;
      const technicalOpen = state.expanded_technical_ids.includes(item.candidate_id) ? " open" : "";
      const active = item.owner === "user";
      const readonly = !active && !canDraft(item, "uncertain");
      const deletable = item.delete_allowed || item.segment_delete_allowed;
      const kept = item.formal_decision === "keep" && !active;
      const preview = !kept && typeof item.proof_after === "string" && item.proof_after;
      const recorded = item.formal_decision && item.formal_decision !== "uncertain";
      const noteVisible = decision && decisionError(item, decision) && decision.verdict === "uncertain";
      const reasonOptions = [...REASONS].map((code) =>
        `<option value='${code}' ${decision?.reason_code === code ? "selected" : ""}>${escapeHtml(REASON_LABELS[code])}</option>`
      ).join("");
      const note = active
        ? (item.formal_reason || item.plain_reason || "请判断这段文字在故事中的用途。")
        : (recorded ? item.formal_reason || `已${FORMAL_LABELS[item.formal_decision]}。` : item.plain_reason || "等待助手检查。");
      const controls = readonly ? "" : `<div class='candidate-decision'>
        <fieldset class='verdict-fieldset'><legend class='sr-only'>处理建议</legend>${["keep", "delete", "uncertain"].map((verdict) => {
          if (!canDraft(item, verdict)) return "";
          const disabled = verdict === "delete" && !deletable;
          const label = verdict === "delete" ? (item.segment_delete_allowed ? "仅删高亮" : "删除整段")
            : verdict === "uncertain" && !active ? "请求重新复核" : VERDICT_LABELS[verdict];
          return `<label class='radio-choice choice-${verdict}${disabled ? " is-disabled" : ""}'><input type='radio' name='verdict-${rootIndex}' value='${verdict}' data-review-choice='${verdict}' data-candidate-id='${escapeHtml(item.candidate_id)}' ${decision?.verdict === verdict ? "checked" : ""} ${disabled ? "disabled" : ""}><span>${escapeHtml(label)}</span></label>`;
        }).join("")}</fieldset>
        <button type='button' class='text-button desktop-undo' data-review-undo ${decision ? "" : "hidden disabled"}>取消本项</button>
        <details class='review-reason-note' ${noteVisible ? "open" : ""}><summary>补充说明</summary>
          <div class='review-form'><label>原因<select data-review-reason ${decision ? "" : "disabled"}>${reasonOptions}</select></label>
          <label>备注<textarea maxlength='500' rows='2' data-review-note placeholder='请补充情节、出处或边界信息' ${decision ? "" : "disabled"}>${escapeHtml(decision?.note || "")}</textarea></label></div>
        </details>
        <p class='field-error' data-review-error role='status' aria-live='polite'>${escapeHtml(decisionError(item, decision))}</p>
      </div>`;
      return `<article class='review-card review-current' data-active-candidate='${escapeHtml(item.candidate_id)}'>
        <div class='proof-sheet'>
          <header class='review-card-head'><div><p class='proof-location'>${escapeHtml(locationText(item))}</p>
          <h3 tabindex='-1' data-review-active-heading aria-keyshortcuts='ArrowUp ArrowDown'>${escapeHtml(active ? item.segment_delete_allowed ? '只删掉高亮部分吗？' : deletable ? '整段都是广告吗？' : '这段话与故事有关吗？' : item.display_title)}</h3></div>
          ${preview ? `<div class='proof-switch' aria-label='显示处理前后'><button type='button' data-proof-mode='before' aria-pressed='true'>${recorded ? "处理前" : "原文"}</button><button type='button' data-proof-mode='after' aria-pressed='false'>查看处理后</button></div>` : ""}</header>
          <div class='review-text'><div class='review-original${isLong ? " is-collapsed" : ""}' id='${textId}' data-proof-before>${highlightedText(runs, {long: isLong, kept})}</div>
            ${preview ? `<div class='review-original' data-proof-after hidden>${escapeHtml(preview)}</div>` : ""}</div>
          ${isLong || hasContext ? `<button type='button' class='text-toggle text-button' data-review-text-toggle data-long='${isLong}' aria-controls='${textId}' aria-expanded='false'>${isLong ? "展开完整正文" : "展开前后文"}</button>` : ""}
          ${otherProofs(item, kept, preview)}
          <p class='plain-reason'>${escapeHtml(note)}</p>
          ${!deletable && active ? "<p class='bounded-notice'>这处没有可安全执行的删除选择。可以保留、补充语境或暂缓。</p>" : ""}
          ${item.anchors_truncated || item.excerpt_truncated ? `<p class='bounded-notice'>已显示 ${item.anchors?.length || 0} / ${Number(item.occurrence_count ?? item.anchors_count ?? 0)} 处的有界摘录。</p>` : ""}
        </div>
        ${controls}
        <details class='technical-evidence' data-technical-id='${escapeHtml(item.candidate_id)}'${technicalOpen}><summary>查看本处记录</summary>${technicalRows(item)}</details>
      </article>`;
    };

    const queueStatus = (item, decision) => {
      if (!decision) return item.owner === "user" ? "待判断" : FORMAL_LABELS[item.formal_decision] || "等待检查";
      const error = decisionError(item, decision);
      if (error) return error.includes("备注") ? "缺备注" : "需更正";
      return decision.verdict === "uncertain" ? "暂缓" : `已选${VERDICT_LABELS[decision.verdict]}`;
    };

    let visibleItems = [];
    let undoHistory = [];
    const directory = root.querySelector("[data-review-directory]");
    const approvedSelection = () => {
      const chosen = state.checked_ids;
      const group = itemById.get(chosen[0])?.batch_group_id;
      const allowed = payload.approved_groups?.[group] || [];
      return chosen.length > 1 && chosen.length === allowed.length && chosen.every((id) =>
        allowed.includes(id) && visibleItems.some((item) => item.candidate_id === id)
      ) ? group : "";
    };
    const patchSummary = () => {
      const count = Object.keys(state.decisions).length;
      let missing = 0, invalid = 0, deferred = 0;
      for (const [id, choice] of Object.entries(state.decisions)) {
        const error = decisionError(itemById.get(id), choice);
        if (error.includes("备注")) missing++;
        else if (error) invalid++;
        else if (choice.verdict === "uncertain") deferred++;
      }
      const valid = count - missing - invalid;
      const progress = root.querySelector("[data-review-progress]");
      if (progress) progress.textContent = valid + " / " + humanItems.length;
      root.querySelector("[data-review-download]").disabled = !count || valid < count;
      copyButton.disabled = !count || missing > 0;
      root.querySelector("[data-review-undo-global]").disabled = !undoHistory.length;
      selectedNode.textContent = valid ? `已准备 ${valid} 条请求` : "尚未准备请求";
      selectedNode.hidden = !valid && humanItems.length > 0;
      const remaining = root.querySelector("[data-review-remaining]");
      const unselected = Math.max(0, humanItems.length - count);
      remaining.textContent = [
        deferred && `含暂缓 ${deferred}`, missing && `缺备注 ${missing}`,
        invalid && `需更正 ${invalid}`, unselected && `未选 ${unselected}`,
      ].filter(Boolean).join(" · ");
      remaining.hidden = !count || !remaining.textContent;
      const group = approvedSelection();
      root.querySelectorAll("[data-review-batch]").forEach((button) => { button.disabled = !group; });
      batchStatus.textContent = group
        ? `本组共 ${state.checked_ids.length} 项，全部在当前页并具有同一处理权限。`
        : state.checked_ids.length ? "当前选择未覆盖一个可批量处理的完整组。" : "尚未选择候选。";
      const mobile = root.querySelector("[data-review-mobile-progress]");
      const human = humanItems.length;
      if (mobile) mobile.textContent = human ? `${valid} / ${human} 已选择` : "全部记录";
      if (mobileCopy) mobileCopy.disabled = copyButton.disabled;
    };

    const toggleDirectory = (opened, restore = false) => {
      root.classList.toggle("directory-open", opened);
      directory?.setAttribute("aria-expanded", String(opened));
      const aside = root.querySelector(".candidate-queue");
      if (opened) {
        aside?.setAttribute("role", "dialog");
        aside?.setAttribute("aria-modal", "true");
        aside?.querySelector("[data-review-directory-close]")?.focus();
      } else if (restore) {
        aside?.removeAttribute("role");
        aside?.removeAttribute("aria-modal");
        directory?.focus();
      }
    };

    const invalidateExport = () => {
      if (copyStatus.dataset.exported) {
        copyStatus.textContent = "选择或备注有变动，请重新下载或复制复核请求。";
        delete copyStatus.dataset.exported;
      }
      copyFallback.hidden = true;
      copyFallback.value = "";
    };
    const patchDecision = (candidateId) => {
      invalidateExport();
      const item = itemById.get(candidateId);
      const decision = state.decisions[candidateId];
      const card = root.querySelector(`[data-active-candidate='${CSS.escape(candidateId)}']`);
      if (card) {
        card.querySelectorAll("[data-review-choice]").forEach((radio) => {
          radio.checked = decision?.verdict === radio.value;
        });
        const proposal = card.querySelector("[data-proposal-value]");
        if (proposal) proposal.textContent = decision ? VERDICT_LABELS[decision.verdict] : "未选择";
        const reason = card.querySelector("[data-review-reason]");
        if (reason) {
          reason.value = decision?.reason_code || "insufficient_context";
          reason.disabled = !decision;
        }
        const note = card.querySelector("[data-review-note]");
        if (note) {
          note.disabled = !decision;
          if (note.value !== (decision?.note || "")) note.value = decision?.note || "";
        }
        const error = card.querySelector("[data-review-error]");
        if (error) error.textContent = decisionError(item, decision);
        const undo = card.querySelector("[data-review-undo]");
        if (undo) undo.hidden = undo.disabled = !decision;
      }
      const queue = root.querySelector(`[data-queue-candidate='${CSS.escape(candidateId)}'] [data-queue-decision]`);
      if (queue) queue.textContent = queueStatus(item, decision);
      patchSummary();
      saveState();
    };

    const renderWorkbench = ({focusPager = false, restoreScroll = false} = {}) => {
      const filtered = filteredItems();
      const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize));
      state.page = Math.max(1, Math.min(state.page, pageCount));
      visibleItems = filtered.slice((state.page - 1) * pageSize, state.page * pageSize);
      if (!visibleItems.some((item) => item.candidate_id === state.active_candidate_id)) {
        state.active_candidate_id = visibleItems.find((item) => item.needs_review)?.candidate_id || visibleItems[0]?.candidate_id || "";
      }
      const active = itemById.get(state.active_candidate_id);
      countNode.textContent = scopeInput.value === "review"
        ? `${filtered.length} 个待判断问题` : `${filtered.length} / ${items.length} 条记录`;
      const reviewOnly = scopeInput.value === "review";
      countNode.hidden = reviewOnly;
      const directoryTitle = reviewOnly
        ? "复核进度 " + (filtered.length > 1 ? "<small>↑ ↓ 换项</small>" : "")
          + "<span data-review-progress aria-live='polite'></span>" : "全部记录";
      const switchText = reviewOnly ? `查看全部记录 · ${items.length}` : `返回待复核 · ${humanItems.length}`;
      resultsNode.innerHTML = `<div class='review-workbench'>
        <aside class='candidate-queue' aria-label='复核目录'>
          <div class='directory-head'><b>${directoryTitle}</b>
            <button type='button' class='quiet-button directory-close' data-review-directory-close>关闭</button></div>
          <div class='queue-scroll'>${renderQueue(visibleItems) || "<p class='empty-state'>没有符合条件的记录。</p>"}</div>
          <nav class='pager' aria-label='候选分页' ${pageCount === 1 ? "hidden" : ""}>
            <button type='button' data-review-page='prev' ${state.page === 1 ? "disabled" : ""}>上一页</button>
            <span aria-current='page'>${state.page} / ${pageCount}</span>
            <button type='button' data-review-page='next' ${state.page === pageCount ? "disabled" : ""}>下一页</button>
          </nav>
          <button type='button' class='text-button all-records-button' data-review-open-all ${!humanItems.length ? "hidden" : ""}>${switchText}</button>
        </aside>${renderActive(active)}</div>`;
      const list = resultsNode.querySelector(".queue-scroll");
      const current = list.querySelector(".is-active");
      if (current) list.scrollTop = current.offsetTop - (list.clientHeight - current.offsetHeight) / 2;
      patchSummary();
      const restoredScroll = state.filters.scroll_y;
      saveState({preserveScroll: restoreScroll});
      if (focusPager) resultsNode.focus({preventScroll: true});
      if (restoreScroll) requestAnimationFrame(() => window.scrollTo({top: restoredScroll || 0, behavior: "instant"}));
    };

    const updateDecision = (candidateId, verdict, {note: suppliedNote = "", group = ""} = {}) => {
      const item = itemById.get(candidateId);
      if (!item || !VERDICTS.has(verdict) || !canDraft(item, verdict)) return false;
      if (verdict === "delete" && !item.delete_allowed && !item.segment_delete_allowed) return;
      const scrollLeft = window.scrollX;
      const scrollTop = window.scrollY;
      const previous = state.decisions[candidateId];
      if (!group) undoHistory.push([[candidateId, previous]]);
      state.decisions[candidateId] = {
        verdict,
        reason_code: previous?.verdict === verdict ? previous.reason_code : defaultReason(verdict),
        note: previous?.note || String(suppliedNote).trim().slice(0, 500),
        ...(group ? {batch_group_id: group} : {}),
      };
      patchDecision(candidateId);
      const restoreScroll = () => window.scrollTo({left: scrollLeft, top: scrollTop, behavior: "instant"});
      restoreScroll();
      requestAnimationFrame(() => requestAnimationFrame(restoreScroll));
      return !decisionError(item, state.decisions[candidateId]);
    };

    const selectNext = () => {
      if (scopeInput.value !== "review") return;
      const filtered = filteredItems();
      const position = filtered.findIndex((item) => item.candidate_id === state.active_candidate_id);
      const pending = (item) => !decisionFor(item) || decisionError(item, decisionFor(item));
      const next = filtered.slice(position + 1).find(pending) || filtered.slice(0, position).find(pending);
      if (!next) {
        copyButton.focus();
        return;
      }
      state.active_candidate_id = next.candidate_id;
      state.page = Math.floor(filtered.indexOf(next) / pageSize) + 1;
      renderWorkbench();
      root.querySelector("[data-review-active-heading]")?.focus({preventScroll: true});
    };

    root.addEventListener("input", (event) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.matches("[data-review-search]")) {
        state.page = 1;
        renderWorkbench();
        target.focus({preventScroll: true});
        return;
      }
      const card = target.closest("[data-active-candidate]");
      const candidateId = card?.dataset.activeCandidate;
      if (!candidateId || !state.decisions[candidateId]) return;
      if (target.matches("[data-review-note]")) {
        state.decisions[candidateId].note = target.value.slice(0, 500);
        patchDecision(candidateId);
      }
    });

    root.addEventListener("keydown", (event) => {
      const target = event.target;
      if (target.matches("[data-review-open],[data-review-active-heading]")
          && ["ArrowDown", "ArrowUp"].includes(event.key)
          && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        event.preventDefault();
        const filtered = filteredItems();
        const current = target.dataset.reviewOpen || state.active_candidate_id;
        const index = filtered.findIndex(item => item.candidate_id === current) + (event.key === "ArrowDown" ? 1 : -1);
        if (!filtered[index]) return;
        state.active_candidate_id = filtered[index].candidate_id;
        state.page = Math.floor(index / pageSize) + 1;
        renderWorkbench();
        const selector = target.dataset.reviewOpen ? ".is-active [data-review-open]" : "[data-review-active-heading]";
        resultsNode.querySelector(selector)?.focus();
        return;
      }
      if (root.classList.contains("directory-open")) {
        if (event.key === "Escape") {
          event.preventDefault();
          toggleDirectory(false, true);
          return;
        }
        if (event.key === "Tab") {
          const buttons = [...root.querySelectorAll(".candidate-queue button:not(:disabled),.candidate-queue input:not(:disabled)")];
          if (event.shiftKey && target === buttons[0]) {
            event.preventDefault();
            buttons.at(-1)?.focus();
          } else if (!event.shiftKey && target === buttons.at(-1)) {
            event.preventDefault();
            buttons[0]?.focus();
          }
        }
      }
      if (
        !(target instanceof HTMLInputElement)
        || !target.matches("[data-review-choice]")
        || (event.key !== " " && event.key !== "Spacebar")
      ) return;
      // Browser defaults can scroll the document after changing a focused radio.
      // Apply the same native radio state explicitly so the review position is stable.
      event.preventDefault();
      if (event.repeat || target.disabled || target.checked) return;
      target.checked = true;
      target.dispatchEvent(new Event("change", {bubbles: true}));
    });

    root.addEventListener("change", async (event) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.matches("[data-review-module],[data-review-scope],[data-review-status]")) {
        state.page = 1;
        renderWorkbench();
        target.focus({preventScroll: true});
        return;
      }
      if (target.matches("[data-review-choice]")) {
        if (updateDecision(target.dataset.candidateId, target.value) && target.value !== "uncertain") {
          selectNext();
        } else {
          const notes = root.querySelector(".review-reason-note");
          if (notes && target.value === "uncertain") {
            notes.open = true;
            notes.querySelector("textarea")?.focus({preventScroll: true});
          } else {
            target.focus({preventScroll: true});
          }
        }
        return;
      }
      const card = target.closest("[data-active-candidate]");
      const candidateId = card?.dataset.activeCandidate;
      if (target.matches("[data-review-reason]") && candidateId && state.decisions[candidateId] && REASONS.has(target.value)) {
        state.decisions[candidateId].reason_code = target.value;
        patchDecision(candidateId);
        target.focus({preventScroll: true});
        return;
      }
      if (target.matches("[data-review-check]")) {
        const checkedId = target.dataset.reviewCheck;
        const checked = new Set(state.checked_ids);
        target.checked ? checked.add(checkedId) : checked.delete(checkedId);
        state.checked_ids = [...checked];
        patchSummary();
        saveState();
        return;
      }
      if (target.matches("[data-review-import-progress]")) {
        const file = target.files?.[0];
        if (!file || file.size > 1_000_000) {
          copyStatus.textContent = "进度文件缺失或过大，已拒绝导入。";
          return;
        }
        try {
          const imported = cleanState(JSON.parse(await file.text()));
          if (!imported) throw new Error("invalid state");
          invalidateExport();
          undoHistory = [];
          state = imported;
          moduleInput.value = state.filters.module;
          scopeInput.value = state.filters.scope;
          statusInput.value = state.filters.status;
          searchInput.value = state.filters.search;
          renderWorkbench({restoreScroll: true});
          copyStatus.textContent = "进度已导入。";
        } catch {
          copyStatus.textContent = "进度与本页状态不匹配或内容无效，已拒绝导入。";
        } finally {
          target.value = "";
        }
      }
    });

    root.addEventListener("toggle", (event) => {
      if (event.target.matches?.("details[data-technical-id]")) {
        const id = event.target.dataset.technicalId;
        const expanded = new Set(state.expanded_technical_ids);
        if (event.target.open) expanded.add(id);
        else expanded.delete(id);
        state.expanded_technical_ids = [...expanded];
        saveState();
      }
    }, true);

    root.closest(".completed-inspection")?.addEventListener("toggle", (event) => {
      if (event.target.open && scopeInput.value === "review") {
        scopeInput.value = "all";
        renderWorkbench();
      }
    });
    document.querySelector("[href='#report-details']")?.addEventListener("click", () => {
      const details = document.getElementById("report-details");
      if (details) details.open = true;
    });

    const serializeRequest = () => {
      const requests = [];
      const grouped = new Map();
      for (const [candidateId, decision] of Object.entries(state.decisions)) {
        const item = itemById.get(candidateId);
        const error = decisionError(item, decision);
        if (error) throw new Error(`${item.display_title}：${error}`);
        const request = {
          candidate_id: candidateId, candidate_fingerprint: item.candidate_fingerprint,
          verdict: decision.verdict, reason_code: decision.reason_code, note: decision.note,
        };
        if (decision.verdict === "delete" && item.segment_delete_allowed) {
          request.edit_plan_id = item.edit_plan_id;
          request.splice_strategy = "exact_segment";
        }
        if (decision.batch_group_id) {
          request.batch_group_id = decision.batch_group_id;
          if (!grouped.has(decision.batch_group_id)) grouped.set(decision.batch_group_id, []);
          grouped.get(decision.batch_group_id).push(candidateId);
        }
        requests.push(request);
      }
      if (!requests.length) throw new Error("请先准备至少一条复核请求。");
      for (const [group, members] of grouped) {
        const allowed = payload.approved_groups[group] || [];
        if (members.length !== allowed.length || !members.every((id) => allowed.includes(id))) {
          throw new Error("有批量请求已变为不完整，请撤销后重新选择。");
        }
      }
      return JSON.stringify({
        schema: "cml.review-request.v2", workspace_identity: payload.workspace_identity,
        review_state_id: payload.review_state_id, delivery_id: payload.delivery_id, requests,
      }, null, 2);
    };

    const download = (serialized, filename) => {
      const url = URL.createObjectURL(new Blob([serialized], {type: "application/json"}));
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      try { link.click(); } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    };

    root.addEventListener("click", async (event) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.matches("[data-review-directory],[data-review-directory-close]")) {
        const opening = !root.classList.contains("directory-open");
        toggleDirectory(opening, !opening);
        return;
      }
      if (target.matches("[data-review-open-all]")) {
        toggleDirectory(false);
        scopeInput.value = scopeInput.value === "all" ? "review" : "all";
        moduleInput.value = statusInput.value = "all";
        searchInput.value = "";
        state.page = 1;
        renderWorkbench();
        root.querySelector("[data-review-active-heading]")?.focus({preventScroll: true});
        return;
      }
      if (target.matches("[data-proof-mode]")) {
        const card = target.closest("[data-active-candidate]");
        const showAfter = target.dataset.proofMode === "after";
        card.querySelector("[data-proof-before]").hidden = showAfter;
        card.querySelector("[data-proof-after]").hidden = !showAfter;
        card.querySelectorAll("[data-extra-before]").forEach(node => { node.hidden = showAfter; });
        card.querySelectorAll("[data-extra-after]").forEach(node => { node.hidden = !showAfter; });
        const toggle = card.querySelector("[data-review-text-toggle]");
        if (toggle) toggle.hidden = showAfter;
        card.querySelectorAll("[data-proof-mode]").forEach((button) => {
          button.setAttribute("aria-pressed", String(button === target));
        });
        return;
      }
      if (target.matches("[data-review-undo-global]")) {
        invalidateExport();
        const edits = undoHistory.pop() || [];
        for (const [id, previous] of edits) {
          if (previous) state.decisions[id] = previous;
          else delete state.decisions[id];
        }
        if (edits.length) {
          state.active_candidate_id = edits[0][0];
          const index = filteredItems().findIndex(item => item.candidate_id === state.active_candidate_id);
          if (index >= 0) state.page = Math.floor(index / pageSize) + 1;
        }
        renderWorkbench();
        return;
      }
      const openButton = target.closest("[data-review-open]");
      if (openButton) {
        toggleDirectory(false);
        state.active_candidate_id = openButton.dataset.reviewOpen;
        renderWorkbench();
        const activeHeading = root.querySelector("[data-review-active-heading]");
        if (window.matchMedia("(max-width: 768px)").matches) {
          activeHeading?.focus?.({preventScroll: true});
          requestAnimationFrame(() => {
            activeHeading?.scrollIntoView?.({block: "start", behavior: "auto"});
          });
          return;
        }
        activeHeading?.focus?.({preventScroll: true});
        return;
      }
      if (target.matches("[data-review-text-toggle]")) {
        const original = document.getElementById(target.getAttribute("aria-controls") || "");
        const expanded = target.getAttribute("aria-expanded") === "true";
        const long = target.dataset.long === "true";
        original?.classList.toggle("is-expanded", !expanded);
        original?.classList.toggle("is-collapsed", expanded && long);
        original?.querySelectorAll("[data-compact-context]").forEach((node) => { node.hidden = !expanded; });
        original?.querySelectorAll("[data-full-context]").forEach((node) => { node.hidden = expanded; });
        target.setAttribute("aria-expanded", String(!expanded));
        target.textContent = `${expanded ? "展开" : "收起"}${long ? "完整正文" : "前后文"}`;
        return;
      }
      if (target.matches("[data-review-undo]")) {
        const candidateId = target.closest("[data-active-candidate]")?.dataset.activeCandidate;
        if (candidateId) {
          undoHistory.push([[candidateId, decisionFor(itemById.get(candidateId))]]);
          delete state.decisions[candidateId];
          patchDecision(candidateId);
        }
        return;
      }
      if (target.matches("[data-review-page]")) {
        state.page += target.dataset.reviewPage === "next" ? 1 : -1;
        renderWorkbench({focusPager: true});
        return;
      }
      if (target.matches("[data-review-check-visible]")) {
        const checked = new Set(state.checked_ids);
        visibleItems.forEach((item) => checked.add(item.candidate_id));
        state.checked_ids = [...checked];
        root.querySelectorAll("[data-review-check]").forEach((checkbox) => { checkbox.checked = true; });
        patchSummary();
        saveState();
        return;
      }
      if (target.matches("[data-review-batch]")) {
        const verdict = target.dataset.reviewBatch;
        const selected = state.checked_ids.map((candidateId) => itemById.get(candidateId)).filter(Boolean);
        const group = approvedSelection();
        if (!group) return;
        const batchNote = String(batchNoteInput?.value || "").trim().slice(0, 500);
        if (verdict === "delete") {
          const blocked = selected.filter((item) => !item.batch_delete_allowed);
          if (blocked.length) {
            batchStatus.textContent = `${blocked.length} 条候选被 Python 安全规则阻止，未执行批量删除。`;
            return;
          }
          if (!window.confirm(`确认给 ${selected.length} 条候选形成删除请求？Agent 仍会重新校验并 dry-run。`)) return;
        }
        const noteRequired = selected.filter((item) => {
          const previous = decisionFor(item);
          const next = {
            verdict,
            reason_code: previous?.reason_code || defaultReason(verdict),
            note: previous?.note || batchNote,
          };
          return decisionError(item, next) === "此选择必须填写备注。";
        });
        if (noteRequired.length) {
          batchStatus.textContent = `${noteRequired.length} 条候选需要说明；请填写批量说明后再形成请求。`;
          batchNoteInput?.focus({preventScroll: true});
          return;
        }
        undoHistory.push(selected.map((item) => [item.candidate_id, decisionFor(item)]));
        selected.forEach((item) => updateDecision(item.candidate_id, verdict, {note: batchNote, group}));
        patchDecision(state.active_candidate_id);
        return;
      }
      if (target.matches("[data-review-clear]")) {
        const requestCount = Object.keys(state.decisions).length;
        if (!requestCount) {
          copyStatus.textContent = "当前没有可清除的复核请求。";
          return;
        }
        if (!window.confirm(`确认清除 ${requestCount} 条尚未应用的复核请求？建议先保存进度。`)) return;
        undoHistory = [];
        state.decisions = {};
        patchDecision(state.active_candidate_id);
        root.querySelectorAll("[data-queue-decision]").forEach((node) => {
          const item = itemById.get(node.closest("[data-queue-candidate]")?.dataset.queueCandidate);
          if (item) node.textContent = queueStatus(item, null);
        });
        copyStatus.textContent = "已清除全部尚未应用的复核请求。";
        return;
      }
      if (target.matches("[data-review-export-progress]")) {
        saveState();
        download(JSON.stringify(state, null, 2), `review-progress-${payload.review_state_id.slice(0, 12)}.json`);
        copyStatus.textContent = "已导出进度。文件含备注和搜索词，请妥善保存。";
        return;
      }
      if (target.matches("[data-review-copy],[data-review-download],[data-review-mobile-copy]")) {
        let serialized;
        try {
          serialized = serializeRequest();
        } catch (error) {
          copyStatus.textContent = error.message;
          return;
        }
        copyStatus.dataset.exported = "true";
        if (target.matches("[data-review-download]")) {
          download(serialized, `review-request-${payload.review_state_id.slice(0, 12)}.json`);
          copyStatus.textContent = "已发起下载，尚未提交。把文件或完整路径发给本机助手，说“按这份选择继续”。";
        } else {
          try {
            await copyText(serialized);
            if (!copyStatus.dataset.exported) return;
            copyFallback.hidden = true;
            copyStatus.textContent = "已复制复核请求，尚未提交。粘贴到原对话即可继续。";
          } catch {
            if (!copyStatus.dataset.exported) return;
            copyFallback.value = serialized;
            copyFallback.hidden = false;
            copyFallback.select();
            copyStatus.textContent = "剪贴板不可用，可以选择下方文本复制。";
          }
        }
        copyStatus.scrollIntoView({block: "nearest"});
      }
    });

    window.addEventListener("beforeunload", saveState);
    renderWorkbench({restoreScroll: true});
  });
})();
