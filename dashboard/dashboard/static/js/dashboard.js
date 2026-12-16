/* static/js/dashboard.js
   Auto-refresh logic and live counter animations for the Integration Hub Dashboard.
*/

(function () {
  "use strict";

  const REFRESH_INTERVAL   = window.REFRESH_INTERVAL   || 30; // seconds
  const WARN_THRESHOLD     = window.QUEUE_WARN_THRESHOLD ?? 10;
  const CRIT_THRESHOLD     = window.QUEUE_CRIT_THRESHOLD ?? 50;
  const DLQ_THRESHOLD      = window.DLQ_WARN_THRESHOLD   ?? 1;
  const I18N               = window.DASHBOARD_I18N || {};

  function t(key, fallback) {
    return (typeof I18N[key] === "string" && I18N[key]) ? I18N[key] : fallback;
  }

  /* ------------------------------------------------------------------ */
  /* Countdown timer                                                      */
  /* ------------------------------------------------------------------ */
  let secondsLeft = REFRESH_INTERVAL;
  let autoRefreshPaused = false;
  const countdownEl = document.getElementById("countdown-num");
  const countdownWrapEl = document.getElementById("refresh-countdown");
  const refreshIconEl = document.getElementById("refresh-icon");
  const lastRefreshedEl = document.getElementById("last-refreshed");
  const liveIndicator = document.getElementById("live-indicator");
  const refreshErrorPill = document.getElementById("refresh-error-pill");
  const togglePauseBtn = document.getElementById("toggle-auto-refresh");

  function setRefreshError(visible) {
    if (refreshErrorPill) refreshErrorPill.style.display = visible ? "inline-flex" : "none";
  }

  function formatRefreshedAt(isoStr) {
    if (!isoStr) return "—";
    return String(isoStr).replace("T", " ").slice(0, 19);
  }

  function updateCountdown() {
    if (countdownEl) countdownEl.textContent = secondsLeft;
  }

  function flashLiveIndicator() {
    if (!liveIndicator) return;
    liveIndicator.classList.add("show");
    setTimeout(() => liveIndicator.classList.remove("show"), 2000);
  }

  /* ------------------------------------------------------------------ */
  /* Number transitions                                                    */
  /* ------------------------------------------------------------------ */
  function prefersReducedMotion() {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function animateCounter(el, newVal) {
    const oldVal = parseInt(el.textContent, 10);
    if (isNaN(oldVal) || oldVal === newVal) {
      el.textContent = newVal;
      return;
    }
    if (prefersReducedMotion()) {
      el.classList.remove("counter-pop");
      el.textContent = newVal;
      return;
    }
    el.classList.add("counter-pop");
    el.textContent = newVal;
    el.addEventListener("animationend", () => el.classList.remove("counter-pop"), { once: true });
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* ------------------------------------------------------------------ */
  /* Update KPI strip                                                      */
  /* ------------------------------------------------------------------ */
  function updateKPIs(kpis) {
    const map = {
      "kpi-total-active":    kpis.total_active_messages,
      "kpi-total-dlq":       kpis.total_dlq_messages,
      "kpi-exceptions-1h":   kpis.exception_count_1h,
      "kpi-flows-healthy":   kpis.flows_healthy,
      "kpi-flows-warning":   kpis.flows_warning,
      "kpi-flows-critical":  kpis.flows_critical,
    };
    for (const [id, val] of Object.entries(map)) {
      const el = document.getElementById(id);
      if (el) animateCounter(el, val);
    }
  }

  /* ------------------------------------------------------------------ */
  /* Update flow cards                                                     */
  /* ------------------------------------------------------------------ */
  function healthClass(health) {
    return health || "unknown";
  }

  function updateFlowCards(flows) {
    for (const flow of flows) {
      const escapedId = CSS.escape(String(flow.id));
      const card = document.querySelector(`[data-flow-id="${escapedId}"]`);
      if (!card) continue;

      // Health class on card (works for both table rows and detail cards)
      card.classList.remove("healthy", "warning", "critical", "unknown");
      card.classList.add(healthClass(flow.health));
      card.dataset.health = flow.health;

      // Status dot
      const dot = card.querySelector(".flow-status-dot");
      if (dot) {
        dot.classList.remove("healthy", "warning", "critical", "unknown");
        dot.classList.add(healthClass(flow.health));
      }

      // Status badge (preserve .flow-health-badge, .large, and any inner status dot)
      const badge = card.querySelector(".flow-health-badge");
      if (badge) {
        const health = healthClass(flow.health);
        badge.classList.remove("healthy", "warning", "critical", "unknown");
        badge.classList.add(health);
        const badgeDot = badge.querySelector(".flow-status-dot");
        if (badgeDot) {
          badgeDot.classList.remove("healthy", "warning", "critical", "unknown");
          badgeDot.classList.add(health);
          badge.replaceChildren(badgeDot, document.createTextNode(" " + health.toUpperCase()));
        } else {
          badge.textContent = health.toUpperCase();
        }
      }

      // Compact table — update active/dlq totals
      const rowActive = card.querySelector(`[data-flow-active="${escapedId}"]`);
      if (rowActive) {
        const pre = flow.pre_queue || {};
        const post = flow.post_queue || {};
        const topic = flow.topic_summary || {};
        const postTopic = flow.post_topic_summary || {};
        const subActive = (flow.subscriptions || []).reduce((s, q) => s + (q.active || 0), 0);
        const total = (pre.active || 0) + (post.active || 0) + (topic.active || 0) + (postTopic.active || 0) + subActive;
        animateCounter(rowActive, total);
        rowActive.className = "text-end count-cell " +
          (total >= CRIT_THRESHOLD ? "critical" : total >= WARN_THRESHOLD ? "warning" : "zero");
      }
      const rowDlq = card.querySelector(`[data-flow-dlq="${escapedId}"]`);
      if (rowDlq) {
        const pre = flow.pre_queue || {};
        const post = flow.post_queue || {};
        const topic = flow.topic_summary || {};
        const postTopic = flow.post_topic_summary || {};
        const subDlq = (flow.subscriptions || []).reduce((s, q) => s + (q.dlq || 0), 0);
        const total = (pre.dlq || 0) + (post.dlq || 0) + (topic.dlq || 0) + (postTopic.dlq || 0) + subDlq;
        animateCounter(rowDlq, total);
        rowDlq.className = "text-end count-cell " + (total >= DLQ_THRESHOLD ? "dlq-warn" : "zero");
      }

      // Detail card header DLQ badge (only present on flows page)
      const pre = flow.pre_queue || {};
      const post = flow.post_queue || {};
      const topic = flow.topic_summary || {};
      const postTopic = flow.post_topic_summary || {};
      const subActive = (flow.subscriptions || []).reduce((s, q) => s + (q.active || 0), 0);
      const subDlq = (flow.subscriptions || []).reduce((s, q) => s + (q.dlq || 0), 0);
      const totalActive = (pre.active || 0) + (post.active || 0) + (topic.active || 0) + (postTopic.active || 0) + subActive;
      const totalDlq = (pre.dlq || 0) + (post.dlq || 0) + (topic.dlq || 0) + (postTopic.dlq || 0) + subDlq;

      const headerDlq = card.querySelector("[data-flow-header-dlq]");
      if (headerDlq) {
        headerDlq.style.display = totalDlq > 0 ? "" : "none";
        const countEl = headerDlq.querySelector("[data-flow-header-dlq-count]");
        if (countEl) animateCounter(countEl, totalDlq);
      }

      // Collapsible flow group header (one per flow on flows page)
      const group = card.closest(".flow-group");
      if (group) {
        const health = healthClass(flow.health);
        const groupDot = group.querySelector("[data-group-health-dot]");
        if (groupDot) {
          groupDot.classList.remove("healthy", "warning", "critical", "unknown");
          groupDot.classList.add(health);
        }
        const groupBadge = group.querySelector("[data-group-health-badge]");
        if (groupBadge) {
          groupBadge.classList.remove("healthy", "warning", "critical", "unknown");
          groupBadge.classList.add(health);
          groupBadge.textContent = health.toUpperCase();
        }
        const groupActive = group.querySelector("[data-group-active]");
        if (groupActive) {
          animateCounter(groupActive, totalActive);
          groupActive.style.color = totalActive >= CRIT_THRESHOLD
            ? "var(--accent-red)"
            : totalActive >= WARN_THRESHOLD
              ? "var(--accent-amber)"
              : "";
        }
        const groupDlq = group.querySelector("[data-group-dlq]");
        if (groupDlq) {
          groupDlq.style.display = totalDlq > 0 ? "" : "none";
          const groupDlqCount = groupDlq.querySelector("[data-group-dlq-count]");
          if (groupDlqCount) animateCounter(groupDlqCount, totalDlq);
        }
      }

      // Detail card pipeline nodes and metric cards (only present on flows page)
      updateQueueNode(card, "pre", flow.pre_queue);
      updateQueueNode(card, "post", flow.post_queue);
      updateSubscriptionNodes(card, flow.subscriptions);
    }
  }

  function updateSubscriptionNodes(card, subscriptions) {
    if (!Array.isArray(subscriptions) || subscriptions.length === 0) return;

    const subsByEntity = new Map();
    for (const sub of subscriptions) {
      const key = sub.entity_name || (sub.topic ? `${sub.topic}/${sub.name}` : sub.name);
      if (key) subsByEntity.set(key, sub);
    }

    // Pipeline arrows tied to a subscription
    for (const arrow of card.querySelectorAll("[data-sub-arrow]")) {
      const sub = subsByEntity.get(arrow.dataset.subArrow);
      if (!sub) continue;
      arrow.classList.remove("healthy", "warning", "critical", "unknown");
      arrow.classList.add(healthClass(sub.health));
    }

    // Pipeline subscription nodes
    for (const node of card.querySelectorAll("[data-sub-node]")) {
      const sub = subsByEntity.get(node.dataset.subNode);
      if (!sub) continue;
      const health = healthClass(sub.health);
      const active = sub.active || 0;
      const dlq = sub.dlq || 0;

      const box = node.querySelector("[data-sub-box]");
      if (box) {
        box.classList.remove("healthy", "warning", "critical", "neutral", "unknown");
        box.classList.add(health);
      }

      const activeEl = node.querySelector("[data-sub-active]");
      if (activeEl) animateCounter(activeEl, active);

      const activeWrap = node.querySelector("[data-sub-active-wrap]");
      if (activeWrap) {
        activeWrap.style.color = health === "critical"
          ? "var(--accent-red)"
          : health === "warning"
            ? "var(--accent-amber)"
            : "var(--text-muted)";
      }

      const dlqEl = node.querySelector("[data-sub-dlq]");
      if (dlqEl) animateCounter(dlqEl, dlq);

      const dlqBadge = node.querySelector("[data-sub-dlq-badge]");
      if (dlqBadge) dlqBadge.style.display = dlq > 0 ? "" : "none";
    }

    // Subscription metric boxes in the detail grid
    for (const metricCard of card.querySelectorAll("[data-sub-card]")) {
      const sub = subsByEntity.get(metricCard.dataset.subCard);
      if (!sub) continue;
      const health = healthClass(sub.health);
      const active = sub.active || 0;
      const dlq = sub.dlq || 0;

      metricCard.classList.remove("healthy", "warning", "critical", "unknown");
      metricCard.classList.add(health);

      const badge = metricCard.querySelector("[data-sub-badge]");
      if (badge) {
        badge.className = `status-badge ${health}`;
        badge.textContent = health;
      }

      const activeEl = metricCard.querySelector("[data-sub-active]");
      if (activeEl) {
        animateCounter(activeEl, active);
        activeEl.className = "qmv-value " +
          (active >= CRIT_THRESHOLD ? "critical" : active >= WARN_THRESHOLD ? "warning" : "ok");
      }

      const dlqEl = metricCard.querySelector("[data-sub-dlq]");
      if (dlqEl) {
        animateCounter(dlqEl, dlq);
        dlqEl.className = "qmv-value " + (dlq >= DLQ_THRESHOLD ? "critical" : "ok");
      }
    }
  }

  function updateQueueNode(card, prefix, queueData) {
    if (!queueData || !queueData.name) return;

    const nodeBox = card.querySelector(`.pipeline-node-box[data-queue="${prefix}"]`);
    if (nodeBox) {
      nodeBox.classList.remove("healthy", "warning", "critical", "neutral", "unknown");
      nodeBox.classList.add(queueData.health || "neutral");
    }

    const activeEl = card.querySelector(`[data-queue-active="${prefix}"]`);
    if (activeEl) animateCounter(activeEl, queueData.active);

    const dlqEl = card.querySelector(`[data-queue-dlq="${prefix}"]`);
    if (dlqEl) {
      animateCounter(dlqEl, queueData.dlq);
      const pill = card.querySelector(`[data-dlq-pill="${prefix}"]`);
      if (pill) pill.style.display = queueData.dlq > 0 ? "" : "none";
    }

    // Arrow
    const arrow = card.querySelector(`.pipeline-arrow-line[data-arrow="${prefix}"]`);
    if (arrow) {
      arrow.classList.remove("healthy", "warning", "critical");
      if (queueData.health && queueData.health !== "unknown") {
        arrow.classList.add(queueData.health);
      }
    }
  }

  /* ------------------------------------------------------------------ */
  /* Update system health badge in header / navbar                        */
  /* ------------------------------------------------------------------ */
  function updateSystemHealth(health) {
    const els = document.querySelectorAll("[data-system-health]");
    for (const el of els) {
      el.className = el.className.replace(/\b(healthy|warning|critical|unknown)\b/g, "");
      el.classList.add(health);
      el.textContent = health === "healthy" ? t("allHealthy", "ALL HEALTHY")
                     : health === "warning"  ? t("warnings", "WARNINGS")
                     : health === "critical" ? t("critical", "CRITICAL")
                     : t("unknown", "UNKNOWN");
    }
  }

  /* ------------------------------------------------------------------ */
  /* Update queue table                                                    */
  /* Full rebuild on every poll so rows are added/removed as queues       */
  /* transition between healthy and non-healthy states.                   */
  /* ------------------------------------------------------------------ */
  function queueStatus(q) {
    if (q.active_message_count >= CRIT_THRESHOLD) return "critical";
    if (q.active_message_count >= WARN_THRESHOLD || q.dead_letter_message_count >= DLQ_THRESHOLD) return "warning";
    return "healthy";
  }

  function updateQueueTable(queues) {
    const table = document.getElementById("queue-table");
    if (!table) return;
    const tbody = table.querySelector("tbody");
    if (!tbody) return;

    // Filter to only non-healthy queues
    const nonHealthy = queues.filter(q => queueStatus(q) !== "healthy");

    // Sort: critical first, then warning; within each group by active desc
    const statusOrder = { critical: 0, warning: 1 };
    nonHealthy.sort((a, b) => {
      const diff = statusOrder[queueStatus(a)] - statusOrder[queueStatus(b)];
      if (diff !== 0) return diff;
      return b.active_message_count - a.active_message_count;
    });

    const rows = [];
    for (const q of nonHealthy) {
      const status = queueStatus(q);
      const active = q.active_message_count;
      const dlq    = q.dead_letter_message_count;
      const sched  = q.scheduled_message_count || 0;

      const activeClass = status === "critical" ? "critical"
                        : active >= WARN_THRESHOLD ? "warning" : "zero";
      const dlqClass = dlq >= DLQ_THRESHOLD ? "dlq-warn" : "zero";

      const tr = document.createElement("tr");
      tr.dataset.queueName = q.name;
      tr.innerHTML =
        `<td class="queue-name-cell" data-col="name">${escapeHtml(q.name)}</td>` +
        `<td class="count-cell text-end ${activeClass}" data-col="active">${active}</td>` +
        `<td class="count-cell text-end ${dlqClass}" data-col="dlq">${dlq}</td>` +
        `<td class="count-cell text-end zero" data-col="sched">${sched}</td>` +
        `<td><span class="status-badge ${status}">${status}</span></td>`;
      rows.push(tr);
    }

    // All-clear row when every queue is healthy
    if (rows.length === 0) {
      const tr = document.createElement("tr");
      const label = window.I18N_ALL_QUEUES_HEALTHY || t("allQueuesHealthy", "All queues healthy");
      tr.innerHTML =
        `<td colspan="5" class="text-center" style="padding:1rem;color:var(--accent-green);">` +
        `<i class="bi bi-check-circle me-1"></i> ${escapeHtml(label)}</td>`;
      rows.push(tr);
    }

    tbody.replaceChildren(...rows);
  }

  /* ------------------------------------------------------------------ */
  /* Alarm summary widgets                                                 */
  /* ------------------------------------------------------------------ */
  function _updateAlarmSummaryCard(prefix, summary) {
    if (!summary) return;
    const card    = document.getElementById(`${prefix}-summary-card`);
    const badge   = document.getElementById(`${prefix}-summary-badge`);
    const critEl  = document.getElementById(`${prefix}-sum-critical`);
    const suppEl  = document.getElementById(`${prefix}-sum-suppressed`);
    const hlthEl  = document.getElementById(`${prefix}-sum-healthy`);
    const pausEl  = document.getElementById(`${prefix}-sum-paused`);
    if (!card) return;

    const { critical = 0, suppressed = 0, healthy = 0, paused = 0, total = 0 } = summary;

    card.classList.remove("alarm-summary--critical", "alarm-summary--suppressed");
    if (critical > 0)        card.classList.add("alarm-summary--critical");
    else if (suppressed > 0) card.classList.add("alarm-summary--suppressed");

    if (badge) {
      badge.className = "status-badge " +
        (critical > 0 ? "critical" : suppressed > 0 ? "suppressed" : total > 0 ? "healthy" : "unknown");
      badge.innerHTML = critical > 0
        ? `<i class="bi bi-exclamation-octagon-fill me-1"></i>${escapeHtml(t("inAlarm", "In Alarm"))}`
        : suppressed > 0
        ? `<i class="bi bi-bell-slash-fill me-1"></i>${escapeHtml(t("suppressed", "Suppressed"))}`
        : total > 0
        ? `<i class="bi bi-check-circle-fill me-1"></i>${escapeHtml(t("allOk", "All OK"))}`
        : `<i class="bi bi-question-circle me-1"></i>${escapeHtml(t("notConfigured", "Not Configured"))}`;
    }

    if (critEl) {
      animateCounter(critEl, critical);
      critEl.className = "alarm-sum-num" + (critical > 0 ? " alarm-sum-red" : "");
    }
    if (suppEl) {
      animateCounter(suppEl, suppressed);
      suppEl.className = "alarm-sum-num" + (suppressed > 0 ? " alarm-sum-amber" : "");
    }
    if (hlthEl) animateCounter(hlthEl, healthy);
    if (pausEl) {
      animateCounter(pausEl, paused);
      pausEl.style.color = paused > 0 ? "var(--accent-cyan)" : "";
    }
  }

  function updateAlarm1Summary(summary) { _updateAlarmSummaryCard("alarm1", summary); }
  function updateAlarm2Summary(summary) { _updateAlarmSummaryCard("alarm2", summary); }
  function updateAlarm3Summary(summary) { _updateAlarmSummaryCard("alarm3", summary); }

  function updateOverviewSummaryStrip(data) {
    if (!document.getElementById("overview-summary-strip")) return;

    const kpis = data.kpis || {};
    const tc = (data.triage && data.triage.counts) ? data.triage.counts : {};
    const queues = Array.isArray(data.queues) ? data.queues : [];

    // 1. Flows summary card
    const fCrit = kpis.flows_critical || 0;
    const fWarn = kpis.flows_warning || 0;
    const fHlth = kpis.flows_healthy || 0;
    const fTot  = tc.flows_total != null ? tc.flows_total : (fCrit + fWarn + fHlth);
    const fState = fCrit > 0 ? "critical" : fWarn > 0 ? "warning" : fTot > 0 ? "healthy" : "unknown";
    const flowsCard = document.getElementById("overview-flows-summary");
    if (flowsCard) flowsCard.className = `ov-sum-card ov-sum-card--${fState}`;
    const flowsBadge = document.getElementById("ov-flows-badge");
    if (flowsBadge) {
      flowsBadge.className = `status-badge ${fState}`;
      flowsBadge.textContent = fCrit > 0 ? `${fCrit} ${ti("criticalLabel", "Critical")}`
        : fWarn > 0 ? `${fWarn} ${ti("warningLabel", "Warning")}`
        : fTot > 0 ? ti("allHealthyLabel", "All Healthy") : ti("unavailableLabel", "Unavailable");
    }
    const fHlthEl = document.getElementById("ov-flows-healthy");
    const fWarnEl = document.getElementById("ov-flows-warning");
    const fCritEl = document.getElementById("ov-flows-critical");
    const fTotEl  = document.getElementById("ov-flows-total");
    if (fHlthEl) animateCounter(fHlthEl, fHlth);
    if (fWarnEl) { animateCounter(fWarnEl, fWarn); fWarnEl.className = "ov-sum-num" + (fWarn > 0 ? " ov-sum-amber" : ""); }
    if (fCritEl) { animateCounter(fCritEl, fCrit); fCritEl.className = "ov-sum-num" + (fCrit > 0 ? " ov-sum-red" : ""); }
    if (fTotEl)  animateCounter(fTotEl, fTot);

    // 2. Queues summary card
    let qCrit = 0;
    let qAlert = 0;
    for (const q of queues) {
      const st = queueStatus(q);
      if (st === "critical") qCrit++;
      if (st !== "healthy") qAlert++;
    }
    const qActive = kpis.total_active_messages || 0;
    const qDlq    = kpis.total_dlq_messages || 0;
    const qState  = (qCrit > 0 || qDlq >= DLQ_THRESHOLD) ? "critical"
                  : qAlert > 0 ? "warning"
                  : queues.length > 0 ? "healthy" : "unknown";
    const queuesCard = document.getElementById("overview-queues-summary");
    if (queuesCard) queuesCard.className = `ov-sum-card ov-sum-card--${qState}`;
    const queuesBadge = document.getElementById("ov-queues-badge");
    if (queuesBadge) {
      queuesBadge.className = `status-badge ${qState}`;
      queuesBadge.textContent = (qCrit > 0 || qDlq >= DLQ_THRESHOLD) ? ti("attentionLabel", "Attention")
        : qAlert > 0 ? `${qAlert} ${ti("warningLabel", "Warning")}`
        : queues.length > 0 ? ti("allHealthyLabel", "All Healthy") : ti("unavailableLabel", "Unavailable");
    }
    const qActEl = document.getElementById("ov-queues-active");
    const qDlqEl = document.getElementById("ov-queues-dlq");
    const qAltEl = document.getElementById("ov-queues-alerts");
    const qTotEl = document.getElementById("ov-queues-total");
    if (qActEl) {
      qActEl.className = "ov-sum-num" + (qActive >= CRIT_THRESHOLD ? " ov-sum-red" : qActive >= WARN_THRESHOLD ? " ov-sum-amber" : "");
    }
    if (qDlqEl) {
      qDlqEl.className = "ov-sum-num" + (qDlq >= DLQ_THRESHOLD ? " ov-sum-red" : "");
    }
    if (qAltEl) {
      animateCounter(qAltEl, qAlert);
      qAltEl.className = "ov-sum-num" + (qCrit > 0 ? " ov-sum-red" : qAlert > 0 ? " ov-sum-amber" : "");
    }
    if (qTotEl) animateCounter(qTotEl, queues.length);

    // 3. Alarms summary card
    const a1 = data.alarm1_summary || {};
    const a2 = data.alarm2_summary || {};
    const a3 = data.alarm3_summary || {};
    const aCrit = (a1.critical || 0) + (a2.critical || 0) + (a3.critical || 0);
    const aSupp = (a1.suppressed || 0) + (a2.suppressed || 0) + (a3.suppressed || 0);
    const aPaus = (a1.paused || 0) + (a2.paused || 0) + (a3.paused || 0);
    const aHlth = (a1.healthy || 0) + (a2.healthy || 0) + (a3.healthy || 0);
    const aTot  = (a1.total || 0) + (a2.total || 0) + (a3.total || 0);
    const aState = aCrit > 0 ? "critical"
                 : aSupp > 0 ? "suppressed"
                 : (aPaus > 0 && aHlth === 0) ? "paused"
                 : aTot > 0 ? "healthy" : "unknown";
    const alarmsCard = document.getElementById("overview-alarms-summary");
    if (alarmsCard) alarmsCard.className = `ov-sum-card ov-sum-card--${aState}`;
    const alarmsBadge = document.getElementById("ov-alarms-badge");
    if (alarmsBadge) {
      alarmsBadge.className = `status-badge ${aState}`;
      alarmsBadge.textContent = aCrit > 0 ? `${aCrit} ${ti("inAlarmLabel", "In Alarm")}`
        : aSupp > 0 ? `${aSupp} ${ti("suppressedLabel", "Suppressed")}`
        : aTot > 0 ? ti("allOkLabel", "All OK") : ti("notConfiguredLabel", "Not Configured");
    }
    const aCritEl = document.getElementById("ov-alarms-critical");
    const aSuppEl = document.getElementById("ov-alarms-suppressed");
    const aPausEl = document.getElementById("ov-alarms-paused");
    const aHlthEl = document.getElementById("ov-alarms-healthy");
    if (aCritEl) { animateCounter(aCritEl, aCrit); aCritEl.className = "ov-sum-num" + (aCrit > 0 ? " ov-sum-red" : ""); }
    if (aSuppEl) { animateCounter(aSuppEl, aSupp); aSuppEl.className = "ov-sum-num" + (aSupp > 0 ? " ov-sum-amber" : ""); }
    if (aPausEl) { animateCounter(aPausEl, aPaus); aPausEl.className = "ov-sum-num" + (aPaus > 0 ? " ov-sum-cyan" : ""); }
    if (aHlthEl) animateCounter(aHlthEl, aHlth);

    const pillConfigs = [
      ["ov-alarm1-pill", `A1 ${ti("inactivityLabel", "Inactivity")}`, a1],
      ["ov-alarm2-pill", `A2 ${ti("outgoingLabel", "Outgoing")}`, a2],
      ["ov-alarm3-pill", `A3 ${ti("failuresLabel", "Failures")}`, a3],
    ];
    for (const [id, label, s] of pillConfigs) {
      const el = document.getElementById(id);
      if (!el) continue;
      const pState = (s.critical || 0) > 0 ? "critical"
                   : (s.suppressed || 0) > 0 ? "warning"
                   : (s.paused || 0) > 0 ? "info"
                   : (s.total || 0) > 0 ? "healthy" : "muted";
      el.className = `ov-mini-pill ov-mini-pill--${pState}`;
      const suffix = (s.critical || 0) > 0 ? ` (${s.critical})` : "";
      el.innerHTML = `<span class="ov-mini-dot"></span>${escapeHtml(label + suffix)}`;
    }
  }

  /** Refresh the "N paused · M scheduled" pill in the page header (partials/pause_macros.html). */
  function updatePauseIndicator(summary) {
    const pill = document.getElementById("pause-indicator");
    if (!pill || !summary) return;
    document.getElementById("pause-indicator-active").textContent = summary.active;
    document.getElementById("pause-indicator-scheduled").textContent = summary.scheduled;
    pill.classList.toggle("pause-indicator--active", summary.active > 0);
    pill.classList.toggle("pause-indicator--scheduled", !summary.active && summary.scheduled > 0);
  }

  function updateRetryDelays(retryRows, retryKpis) {
    if (!Array.isArray(retryRows)) return;

    const reportingEl = document.getElementById("retry-flows-reporting");
    if (reportingEl && retryKpis && typeof retryKpis.flows_reporting === "number") {
      animateCounter(reportingEl, retryKpis.flows_reporting);
    }

    const over1mEl = document.getElementById("retry-flows-over-1m");
    if (over1mEl && retryKpis && typeof retryKpis.flows_over_1m === "number") {
      animateCounter(over1mEl, retryKpis.flows_over_1m);
    }

    const tbody = document.querySelector("#retry-delay-table tbody");
    if (!tbody) return;

    if (retryRows.length === 0) {
      tbody.innerHTML = `
        <tr>
          <td colspan="6" class="text-center" style="padding:1rem; color:var(--text-muted);">
            ${escapeHtml(t("noRetryDelays", "No retry delays over 60 seconds were observed in the last hour."))}
          </td>
        </tr>
      `;
      return;
    }

    const ALLOWED_STATUS = new Set(["healthy", "warning", "critical", "unknown", "suppressed", "paused"]);
    const rowsHtml = retryRows
      .filter((row) => row && row.workflow_id)
      .map((row) => {
        const wid = String(row.workflow_id);
        const safeWid = escapeHtml(wid);
        const safeLabel = escapeHtml(row.flow_label || wid);
        const delayClass = row.over_1m ? "critical" : (row.delay_seconds != null ? "warning" : "zero");
        const delayDisplay = escapeHtml(row.delay_display || t("metricUnavailable", "Metric unavailable"));
        const attemptDisplay = escapeHtml(row.attempt != null ? String(row.attempt) : "—");
        const queueDisplay = escapeHtml(row.queue || "—");
        const seenDisplay = escapeHtml(row.timestamp ? String(row.timestamp).replace("T", " ").slice(0, 19) : "—");
        const statusClass = ALLOWED_STATUS.has(row.status) ? row.status : "unknown";
        const statusText = escapeHtml(row.over_1m
          ? t("retryOver1m", "1 min +")
          : (row.delay_seconds != null ? t("retryObserved", "Observed") : t("retryUnavailable", "Unavailable")));

        return `
          <tr data-retry-workflow-id="${safeWid}">
            <td style="font-weight:600;">${safeLabel}</td>
            <td class="text-end count-cell ${delayClass}" id="retry-delay-${safeWid}">${delayDisplay}</td>
            <td class="text-end" id="retry-attempt-${safeWid}">${attemptDisplay}</td>
            <td class="font-mono" style="font-size:0.68rem;" id="retry-queue-${safeWid}">${queueDisplay}</td>
            <td class="font-mono" style="font-size:0.68rem;" id="retry-seen-${safeWid}">${seenDisplay}</td>
            <td><span class="status-badge ${statusClass}" id="retry-status-${safeWid}">${statusText}</span></td>
          </tr>
        `;
      })
      .join("");

    tbody.innerHTML = rowsHtml;
  }

  /* ------------------------------------------------------------------ */
  /* Poll /api/status                                                      */
  /* ------------------------------------------------------------------ */
  let refreshInFlight = false;
  let lastRefreshAt = Date.now();

  async function refreshData() {
    if (refreshInFlight) return;
    refreshInFlight = true;
    if (refreshIconEl) refreshIconEl.classList.add("spin-icon");
    try {
      const resp = await fetch("/api/status");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();

      updateKPIs(data.kpis);
      updateFlowCards(data.flows);
      updateSystemHealth(data.system_health);
      updateQueueTable(data.queues);
      updateAlarm1Summary(data.alarm1_summary);
      updateAlarm2Summary(data.alarm2_summary);
      updateAlarm3Summary(data.alarm3_summary);
      updateOverviewSummaryStrip(data);
      updatePauseIndicator(data.pause_summary);
      updateRetryDelays(data.retry_delays, data.retry_delay_kpis);
      if (data.triage) {
        updateOverviewTriage(data.triage);
      }

      if (lastRefreshedEl) {
        lastRefreshedEl.textContent = formatRefreshedAt(data.refreshed_at);
      }

      setRefreshError(false);
      lastRefreshAt = Date.now();
      flashLiveIndicator();
      document.dispatchEvent(new CustomEvent('dataupdated'));
    } catch (err) {
      console.warn("Dashboard refresh failed:", err);
      setRefreshError(true);
    } finally {
      refreshInFlight = false;
      if (refreshIconEl) refreshIconEl.classList.remove("spin-icon");
    }
  }

  /* ------------------------------------------------------------------ */
  /* Tick every second, refresh when countdown hits 0                     */
  /* ------------------------------------------------------------------ */
  function tick() {
    if (document.hidden || autoRefreshPaused) return;
    secondsLeft--;
    if (secondsLeft <= 0) {
      secondsLeft = REFRESH_INTERVAL;
      refreshData();
    }
    updateCountdown();
  }

  updateCountdown();
  setInterval(tick, 1000);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !autoRefreshPaused && Date.now() - lastRefreshAt >= REFRESH_INTERVAL * 1000) {
      secondsLeft = REFRESH_INTERVAL;
      updateCountdown();
      refreshData();
    }
  });

  /* ------------------------------------------------------------------ */
  /* Pause / Resume auto-refresh toggle                                   */
  /* ------------------------------------------------------------------ */
  if (togglePauseBtn) {
    togglePauseBtn.addEventListener("click", () => {
      autoRefreshPaused = !autoRefreshPaused;
      togglePauseBtn.setAttribute("aria-pressed", String(autoRefreshPaused));
      togglePauseBtn.classList.toggle("is-paused", autoRefreshPaused);
      if (countdownWrapEl) countdownWrapEl.classList.toggle("is-paused", autoRefreshPaused);
      const icon = togglePauseBtn.querySelector("i");
      const label = togglePauseBtn.querySelector("span");
      if (icon) icon.className = autoRefreshPaused ? "bi bi-play-fill" : "bi bi-pause-fill";
      if (label) {
        label.textContent = autoRefreshPaused
          ? (togglePauseBtn.dataset.resumeLabel || "Resume")
          : (togglePauseBtn.dataset.pauseLabel || "Pause");
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Manual refresh button                                                 */
  /* ------------------------------------------------------------------ */
  const manualRefreshBtn = document.getElementById("manual-refresh");
  if (manualRefreshBtn) {
    manualRefreshBtn.addEventListener("click", () => {
      secondsLeft = REFRESH_INTERVAL;
      refreshData();
    });
  }

  /* ------------------------------------------------------------------ */
  /* Sortable table                                                        */
  /* ------------------------------------------------------------------ */
  function initSortableTable(tableId) {
    if (typeof window.initSortableTable === "function") {
      window.initSortableTable(tableId);
      return;
    }
    const table = document.getElementById(tableId);
    if (!table) return;
    const headers = table.querySelectorAll("thead th[data-sort]");
    let currentCol = null;
    let asc = true;

    function activate(th) {
      const col = th.dataset.sort;
      if (currentCol === col) {
        asc = !asc;
      } else {
        asc = true;
        currentCol = col;
      }
      headers.forEach((h) => {
        h.classList.remove("sorted");
        h.setAttribute("aria-sort", "none");
        const icon = h.querySelector(".sort-icon");
        if (icon) icon.textContent = "";
      });
      th.classList.add("sorted");
      th.setAttribute("aria-sort", asc ? "ascending" : "descending");
      const icon = th.querySelector(".sort-icon");
      if (icon) icon.textContent = asc ? " ↑" : " ↓";
      sortTable(table, col, asc);
    }

    headers.forEach((th) => {
      th.tabIndex = 0;
      th.setAttribute("aria-sort", "none");
      th.addEventListener("click", () => activate(th));
      th.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          activate(th);
        }
      });
    });
  }

  function sortTable(table, col, asc) {
    const tbody = table.querySelector("tbody");
    const rows = Array.from(tbody.querySelectorAll("tr"));
    rows.sort((a, b) => {
      const aCell = a.querySelector(`td[data-col="${col}"]`);
      const bCell = b.querySelector(`td[data-col="${col}"]`);
      if (!aCell || !bCell) return 0;
      const aVal = parseInt(aCell.textContent, 10);
      const bVal = parseInt(bCell.textContent, 10);
      if (!isNaN(aVal) && !isNaN(bVal)) return asc ? aVal - bVal : bVal - aVal;
      return asc
        ? aCell.textContent.localeCompare(bCell.textContent)
        : bCell.textContent.localeCompare(aCell.textContent);
    });
    rows.forEach((r) => tbody.appendChild(r));
  }

  /* ------------------------------------------------------------------ */
  /* Flow search & filter (overview + flows pages)                       */
  /* ------------------------------------------------------------------ */
  let _flowFilter = "all";

  window.setFlowFilter = function (btn, filter) {
    _flowFilter = filter;
    document.querySelectorAll(".flow-filter-btn").forEach((b) => b.classList.remove("active"));
    if (btn) btn.classList.add("active");
    filterFlows();
  };

  window.toggleFlowContacts = function (btn) {
    const card = btn.closest(".flow-detail-card") || btn.parentElement.parentElement;
    const panel = card ? card.querySelector(".flow-linked-contacts") : null;
    if (!panel) return;
    const isOpen = !panel.hasAttribute("hidden");
    const icon = document.createElement("i");
    if (isOpen) {
      panel.setAttribute("hidden", "");
      btn.setAttribute("aria-expanded", "false");
      icon.className = "bi bi-eye me-1";
      btn.replaceChildren(icon, document.createTextNode(" " + (btn.dataset.showLabel || "Show contacts")));
    } else {
      panel.removeAttribute("hidden");
      btn.setAttribute("aria-expanded", "true");
      icon.className = "bi bi-eye-slash me-1";
      btn.replaceChildren(icon, document.createTextNode(" " + (btn.dataset.hideLabel || "Hide contacts")));
    }
  };
  window.filterFlows = function () {
    const q = (document.getElementById("flow-search")?.value || "").toLowerCase().trim();

    // ── Compact table rows (Overview page) ──────────────────────────────
    const rows = document.querySelectorAll(".flow-row");
    if (rows.length) {
      let visible = 0;
      rows.forEach((row) => {
        const searchable = (row.dataset.search || row.dataset.label || "").toLowerCase();
        const health = row.dataset.health || "unknown";
        const show = (!q || searchable.includes(q)) && (_flowFilter === "all" || health === _flowFilter);
        row.style.display = show ? "" : "none";
        if (show) visible++;
      });
      const noResults = document.getElementById("flow-no-results");
      if (noResults) noResults.style.display = visible === 0 && rows.length > 0 ? "" : "none";
      return;
    }

    // ── Grouped flow cards (Flows detail page) ──────────────────────────
    const groups = document.querySelectorAll(".flow-group");
    if (groups.length) {
      groups.forEach((group) => {
        const cards = group.querySelectorAll(".flow-detail-card");
        let groupVisible = 0;
        cards.forEach((card) => {
          const searchable = (card.dataset.search || card.dataset.label || "").toLowerCase();
          const health = card.dataset.health || "unknown";
          const show = (!q || searchable.includes(q)) && (_flowFilter === "all" || health === _flowFilter);
          card.style.display = show ? "" : "none";
          if (show) groupVisible++;
        });
        group.style.display = groupVisible > 0 ? "" : "none";
        // Auto-expand groups that have matching results when searching
        if (q && groupVisible > 0) {
          setGroupExpanded(group, true);
        }
      });
      const noResults = document.getElementById("flow-no-results");
      const totalVisible = document.querySelectorAll(".flow-group:not([style*='display: none']) .flow-detail-card:not([style*='display: none'])").length;
      if (noResults) noResults.style.display = totalVisible === 0 ? "" : "none";
      return;
    }

    // ── Flat flow cards fallback ─────────────────────────────────────────
    const cards = document.querySelectorAll(".flow-card, .flow-detail-card");
    let visible = 0;
    cards.forEach((card) => {
      const searchable = (card.dataset.search || card.dataset.label || "").toLowerCase();
      const health = card.dataset.health || "unknown";
      const show = (!q || searchable.includes(q)) && (_flowFilter === "all" || health === _flowFilter);
      card.style.display = show ? "" : "none";
      if (show) visible++;
    });
    const noResults = document.getElementById("flow-no-results");
    if (noResults) noResults.style.display = visible === 0 && cards.length > 0 ? "" : "none";
  };

  /* ------------------------------------------------------------------ */
  /* Flow group collapse / expand (Flows detail page)                   */
  /* ------------------------------------------------------------------ */
  function setGroupExpanded(groupEl, expanded) {
    const body = groupEl.querySelector(".flow-group-body");
    const header = groupEl.querySelector(".flow-group-header");
    const chevron = groupEl.querySelector(".flow-group-chevron");
    if (!body) return;
    if (expanded) {
      body.classList.add("expanded");
      if (chevron) chevron.style.transform = "rotate(0deg)";
    } else {
      body.classList.remove("expanded");
      if (chevron) chevron.style.transform = "rotate(-90deg)";
    }
    if (header) header.setAttribute("aria-expanded", String(Boolean(expanded)));
    // Persist to sessionStorage
    try {
      const states = JSON.parse(sessionStorage.getItem("flowGroupStates") || "{}");
      const groupKey = groupEl.dataset.groupId || groupEl.dataset.source;
      if (groupKey) {
        states[groupKey] = expanded;
        sessionStorage.setItem("flowGroupStates", JSON.stringify(states));
      }
    } catch (_) { /* ignore */ }
  }

  window.toggleFlowGroup = function (headerEl) {
    const group = headerEl.closest(".flow-group");
    if (!group) return;
    const body = group.querySelector(".flow-group-body");
    setGroupExpanded(group, !body.classList.contains("expanded"));
  };

  window.setAllFlowGroups = function (expanded) {
    document.querySelectorAll(".flow-group").forEach((group) => {
      if (group.style.display === "none") return;
      setGroupExpanded(group, expanded);
    });
  };

  // Restore group states from sessionStorage on load
  (function restoreGroupStates() {
    try {
      const states = JSON.parse(sessionStorage.getItem("flowGroupStates") || "{}");
      document.querySelectorAll(".flow-group").forEach((group) => {
        const groupKey = group.dataset.groupId || group.dataset.source;
        if (groupKey && groupKey in states) setGroupExpanded(group, states[groupKey]);
      });
    } catch (_) { /* ignore */ }
  })();

  // Ensure direct fragment navigation (e.g. /flows#flow-phw-to-mpi) expands its parent group
  function expandHashTarget() {
    const hash = window.location.hash;
    if (!hash || hash.length < 2) return;
    let targetId;
    try {
      targetId = decodeURIComponent(hash.slice(1));
    } catch (_) {
      return;
    }
    const target = document.getElementById(targetId);
    if (!target) return;
    const group = target.closest(".flow-group");
    if (group) {
      setGroupExpanded(group, true);
    }
    target.scrollIntoView({ behavior: prefersReducedMotion() ? "auto" : "smooth", block: "start" });
  }
  expandHashTarget();
  window.addEventListener("hashchange", expandHashTarget);

  initSortableTable("queue-table");

  /* ------------------------------------------------------------------ */
  /* Exception-First Triage Overview (interactive filter, expand & poll) */
  /* ------------------------------------------------------------------ */
  const triageRoot = document.getElementById("overview-triage-root");
  const triageExpandedIds = new Set();
  let triageActiveFilter = "all";
  let lastTriageChipsHtml = null;
  let lastTriageFeedHtml = null;
  let lastTriageHealthyHtml = null;

  function captureTriageFocus() {
    if (!triageRoot) return null;
    const active = document.activeElement;
    if (!active || !triageRoot.contains(active)) return null;

    if (active.matches && active.matches("[data-triage-toggle]")) {
      return { kind: "toggle", issueId: active.dataset.triageToggle || "" };
    }
    const card = active.closest ? active.closest(".triage-card") : null;
    if (card && active.matches && active.matches("a[href]")) {
      return {
        kind: "drawer-link",
        issueId: card.dataset.issueId || "",
        href: active.getAttribute("href") || "",
      };
    }
    if (active.matches && active.matches("[data-triage-filter]")) {
      return { kind: "filter", filter: active.dataset.triageFilter || "all" };
    }
    if (active.matches && active.matches(".triage-healthy-chip")) {
      return { kind: "healthy-chip", flowId: active.dataset.flowId || "" };
    }
    return null;
  }

  function restoreTriageFocus(saved) {
    if (!triageRoot || !saved) return;
    // If focus is still inside triageRoot on an attached element, no restoration needed.
    if (document.activeElement && triageRoot.contains(document.activeElement)) return;

    let target = null;
    if (saved.kind === "toggle" && saved.issueId) {
      target = triageRoot.querySelector(`[data-triage-toggle="${CSS.escape(saved.issueId)}"]`);
      if (!target) {
        target = triageRoot.querySelector("[data-triage-toggle]") || document.getElementById("triage-flow-search");
      }
    } else if (saved.kind === "drawer-link" && saved.issueId) {
      const card = triageRoot.querySelector(`.triage-card[data-issue-id="${CSS.escape(saved.issueId)}"]`);
      if (card) {
        const links = card.querySelectorAll(".triage-card-drawer a[href]");
        for (const a of links) {
          if (a.getAttribute("href") === saved.href) {
            target = a;
            break;
          }
        }
        if (!target) target = card.querySelector("[data-triage-toggle]");
      }
      if (!target) {
        target = triageRoot.querySelector("[data-triage-toggle]") || document.getElementById("triage-flow-search");
      }
    } else if (saved.kind === "filter") {
      target =
        triageRoot.querySelector(`[data-triage-filter="${CSS.escape(saved.filter)}"]`) ||
        triageRoot.querySelector("[data-triage-filter]") ||
        document.getElementById("triage-flow-search");
    } else if (saved.kind === "healthy-chip" && saved.flowId) {
      target =
        triageRoot.querySelector(`.triage-healthy-chip[data-flow-id="${CSS.escape(saved.flowId)}"]`) ||
        triageRoot.querySelector(".triage-healthy-chip") ||
        document.getElementById("triage-flow-search");
    }

    if (target && typeof target.focus === "function") {
      target.focus({ preventScroll: true });
    }
  }

  function ti(key, fallback) {
    const dict = window.TRIAGE_I18N || {};
    return (typeof dict[key] === "string" && dict[key]) ? dict[key] : fallback;
  }

  function safeHexColor(val, fallback) {
    return /^#[0-9a-fA-F]{3,8}$/.test(String(val || "")) ? String(val) : fallback;
  }

  function safeBiClass(val, fallback) {
    return /^[a-z0-9\- ]+$/i.test(String(val || "")) ? String(val) : fallback;
  }

  function applyTriageFilters() {
    if (!triageRoot) return;
    const searchEl = document.getElementById("triage-flow-search");
    const q = (searchEl ? searchEl.value : "").toLowerCase().trim();

    // Filter issue cards
    const cards = triageRoot.querySelectorAll(".triage-card");
    let visibleIssues = 0;
    cards.forEach((card) => {
      const cats = (card.dataset.categories || "").split(/\s+/).filter(Boolean);
      const searchable = (card.dataset.search || "").toLowerCase();
      const matchFilter = triageActiveFilter === "all" || cats.includes(triageActiveFilter);
      const matchSearch = !q || searchable.includes(q);
      const show = matchFilter && matchSearch;
      card.style.display = show ? "" : "none";
      if (show) visibleIssues++;
    });
    const noFilterEl = document.getElementById("triage-no-filter-matches");
    if (noFilterEl) {
      noFilterEl.style.display = cards.length > 0 && visibleIssues === 0 ? "" : "none";
    }

    // Filter healthy chips
    const chips = triageRoot.querySelectorAll(".triage-healthy-chip");
    let visibleHealthy = 0;
    chips.forEach((chip) => {
      const searchable = (chip.dataset.search || "").toLowerCase();
      const show = !q || searchable.includes(q);
      chip.style.display = show ? "" : "none";
      if (show) visibleHealthy++;
    });
    const noSearchEl = document.getElementById("triage-no-search-matches");
    if (noSearchEl) {
      noSearchEl.style.display = chips.length > 0 && visibleHealthy === 0 ? "" : "none";
    }
  }

  function renderTriageIssueCard(issue, idx) {
    const urls = window.TRIAGE_URLS || {};
    const flowsUrl = urls.flows || "/flows";
    const sbUrl = urls.serviceBus || "/service-bus";
    const excUrl = urls.exceptions || "/exceptions";
    const alarmsFlowUrl = urls.alarmsFlow || "/alarms/by-flow";
    const traceBase = urls.traceBase || "/trace/__OP__";

    const issueId = String(issue.id || "");
    const sev = issue.severity === "critical" ? "critical" : "warning";
    const isOpen = triageExpandedIds.has(issueId);
    const drawerId = `drawer-live-${idx}`;
    const iconCls = safeBiClass(issue.icon, "bi-diagram-3");
    const colour = safeHexColor(issue.colour, "#12A3C9");

    const pills = [];
    if ((issue.active_messages || 0) >= WARN_THRESHOLD) {
      const cls = issue.active_messages >= CRIT_THRESHOLD ? "critical" : "warning";
      pills.push(`<span class="triage-pill triage-pill--${cls}">${escapeHtml(issue.active_messages)} ${escapeHtml(ti("queued", "queued"))}</span>`);
    }
    if ((issue.dlq_messages || 0) >= DLQ_THRESHOLD) {
      pills.push(`<span class="triage-pill triage-pill--critical">${escapeHtml(issue.dlq_messages)} ${escapeHtml(ti("dlq", "DLQ"))}</span>`);
    }
    for (const alm of (issue.alarms || [])) {
      const cls = alm.status === "critical" ? "critical" : "warning";
      pills.push(`<span class="triage-pill triage-pill--${cls}"><i class="bi bi-bell-fill"></i> ${escapeHtml(alm.alarm_label)} · ${escapeHtml(alm.status)}</span>`);
    }
    if (issue.retry) {
      pills.push(`<span class="triage-pill triage-pill--warning"><i class="bi bi-hourglass-split"></i> ${escapeHtml(ti("retryWait", "Retry wait"))} ${escapeHtml(issue.retry.delay_display)}</span>`);
    }
    if (Array.isArray(issue.exceptions) && issue.exceptions.length > 0) {
      const first = issue.exceptions[0];
      const cls = (first.severity || 0) >= 4 ? "critical" : "muted";
      const extra = issue.exceptions.length > 1 ? ` (+${issue.exceptions.length - 1})` : "";
      pills.push(`<span class="triage-pill triage-pill--${cls}"><i class="bi bi-bug-fill"></i> ${escapeHtml(first.type)}${escapeHtml(extra)}</span>`);
    }

    const boxes = [];
    if (Array.isArray(issue.entities) && issue.entities.length > 0) {
      const entLines = issue.entities.map((ent) => {
        const dlqStyle = (ent.dlq || 0) > 0 ? ' style="color:var(--accent-red);font-weight:600;"' : "";
        return `<div class="triage-drawer-item font-mono" style="font-size:0.74rem;">${escapeHtml(ent.name)}</div>` +
               `<div class="triage-drawer-item-sub">${escapeHtml(ent.active)} active · <span${dlqStyle}>${escapeHtml(ent.dlq)} ${escapeHtml(ti("dlq", "DLQ"))}</span></div>`;
      }).join("");
      boxes.push(`<div class="triage-drawer-box"><div class="triage-drawer-box-title">${escapeHtml(ti("serviceBusBox", "Service Bus"))}</div>${entLines}</div>`);
    }

    if ((Array.isArray(issue.alarms) && issue.alarms.length > 0) || issue.retry) {
      const almLines = (issue.alarms || []).map((alm) =>
        `<div class="triage-drawer-item"><strong>${escapeHtml(alm.alarm_label)}</strong> (${escapeHtml(alm.alarm_type)})</div>` +
        `<div class="triage-drawer-item-sub">${escapeHtml(alm.detail)}</div>`
      ).join("");
      const retryLines = issue.retry
        ? `<div class="triage-drawer-item" style="color:var(--accent-amber);"><strong>${escapeHtml(ti("retryWait", "Retry wait"))}: ${escapeHtml(issue.retry.delay_display)}</strong>${issue.retry.attempt != null ? ` (attempt ${escapeHtml(issue.retry.attempt)})` : ""}</div>` +
          (issue.retry.queue ? `<div class="triage-drawer-item-sub font-mono">${escapeHtml(issue.retry.queue)}</div>` : "")
        : "";
      boxes.push(`<div class="triage-drawer-box"><div class="triage-drawer-box-title">${escapeHtml(ti("alarmsRetryBox", "Alarms & Retries"))}</div>${almLines}${retryLines}</div>`);
    }

    if (Array.isArray(issue.exceptions) && issue.exceptions.length > 0) {
      const excLines = issue.exceptions.map((exc) => {
        const col = (exc.severity || 0) >= 4 ? "var(--accent-red)" : "var(--accent-amber)";
        return `<div class="triage-drawer-item"><strong style="color:${col};">${escapeHtml(exc.type)}</strong> ` +
               `<span class="font-mono" style="font-size:0.7rem;color:var(--accent-cyan);margin-left:0.3rem;">${escapeHtml(exc.app)}</span></div>` +
               `<div class="triage-drawer-item-sub">${escapeHtml(exc.message)}</div>`;
      }).join("");
      boxes.push(`<div class="triage-drawer-box"><div class="triage-drawer-box-title">${escapeHtml(ti("exceptionsBox", "Recent Exceptions (1h)"))}</div>${excLines}</div>`);
    }

    const links = [];
    if (issue.flow_id) {
      const encFid = encodeURIComponent(issue.flow_id);
      links.push(`<a href="${escapeHtml(flowsUrl)}#flow-${escapeHtml(encFid)}" class="btn-dash btn-dash--primary btn-dash-sm"><i class="bi bi-diagram-3"></i> ${escapeHtml(ti("flowPipeline", "Flow Pipeline"))}</a>`);
      links.push(`<a href="${escapeHtml(alarmsFlowUrl)}?flow=${escapeHtml(encFid)}" class="btn-dash btn-dash-sm"><i class="bi bi-bell"></i> ${escapeHtml(ti("alarmRules", "Alarm Rules"))}</a>`);
    }
    if ((issue.entities && issue.entities.length > 0) || issue.kind === "queues") {
      links.push(`<a href="${escapeHtml(sbUrl)}" class="btn-dash btn-dash-sm"><i class="bi bi-stack"></i> ${escapeHtml(ti("serviceBusBox", "Service Bus"))}</a>`);
    }
    if (issue.exceptions && issue.exceptions.length > 0) {
      links.push(`<a href="${escapeHtml(excUrl)}" class="btn-dash btn-dash-sm"><i class="bi bi-bug"></i> ${escapeHtml(ti("openExceptions", "View Exceptions"))}</a>`);
      if (issue.exceptions[0].operation_id) {
        const traceHref = traceBase.replace("__OP__", encodeURIComponent(issue.exceptions[0].operation_id));
        links.push(`<a href="${escapeHtml(traceHref)}" class="btn-dash btn-dash-sm"><i class="bi bi-diagram-2"></i> ${escapeHtml(ti("openTrace", "Open Trace"))}</a>`);
      }
    }

    const cats = Array.isArray(issue.categories) ? issue.categories.join(" ") : sev;
    return `
      <article class="triage-card triage-card--${sev}"
               data-issue-id="${escapeHtml(issueId)}"
               data-categories="${escapeHtml(cats)}"
               data-search="${escapeHtml(issue.search_text || "")}">
        <button type="button"
                class="triage-card-toggle"
                data-triage-toggle="${escapeHtml(issueId)}"
                aria-expanded="${isOpen ? "true" : "false"}"
                aria-controls="${drawerId}">
          <div class="triage-card-main">
            <div class="triage-card-title-row">
              <span class="status-badge ${sev}">${sev.toUpperCase()}</span>
              <span style="color:${colour};"><i class="${escapeHtml(iconCls)}"></i></span>
              <span class="triage-card-title">${escapeHtml(issue.title)}</span>
              ${issue.subtitle ? `<span class="triage-card-route">${escapeHtml(issue.subtitle)}</span>` : ""}
            </div>
            <div class="triage-signal-pills">${pills.join("")}</div>
          </div>
          <span class="triage-card-chevron">
            <span data-chevron-label>${escapeHtml(isOpen ? ti("hide", "Hide") : ti("inspect", "Inspect"))}</span>
            <i class="bi bi-chevron-${isOpen ? "up" : "down"}" aria-hidden="true"></i>
          </span>
        </button>
        <div class="triage-card-drawer" id="${drawerId}"${isOpen ? "" : " hidden"}>
          <div class="triage-drawer-grid">${boxes.join("")}</div>
          <div class="triage-drawer-actions">
            <div class="triage-drawer-links">${links.join("")}</div>
          </div>
        </div>
      </article>
    `;
  }

  function updateOverviewTriage(triage) {
    if (!triageRoot || !triage) return;
    const savedFocus = captureTriageFocus();
    const tc = triage.counts || {};
    const overall = ["critical", "warning", "healthy", "unknown"].includes(triage.overall_health)
      ? triage.overall_health
      : "unknown";
    const urls = window.TRIAGE_URLS || {};

    // Hero banner
    const hero = document.getElementById("triage-hero");
    if (hero) {
      hero.className = `triage-hero triage-hero--${overall}`;
    }
    const heroIcon = document.getElementById("triage-hero-icon");
    if (heroIcon) {
      const iconCls = overall === "critical" ? "bi-exclamation-octagon-fill"
                    : overall === "warning"  ? "bi-exclamation-triangle-fill"
                    : overall === "healthy"  ? "bi-check-circle-fill"
                    : "bi-cloud-slash-fill";
      heroIcon.innerHTML = `<i class="bi ${iconCls}"></i>`;
    }
    const headline = document.getElementById("triage-hero-headline");
    if (headline) {
      if (tc.issues === 1) {
        headline.textContent = ti("issuesTitleOne", "1 issue needs attention");
      } else if ((tc.issues || 0) > 1) {
        headline.textContent = ti("issuesTitleMany", "{n} issues need attention").replace("{n}", String(tc.issues));
      } else if (overall === "healthy" && (tc.flows_total || 0) > 0) {
        headline.textContent = ti("allHealthyTitle", "All {n} integration flows healthy").replace("{n}", String(tc.flows_total));
      } else if (overall === "healthy") {
        headline.textContent = ti("allHealthySingle", "All integration flows healthy");
      } else {
        headline.textContent = ti("unavailableTitle", "Hub status unavailable");
      }
    }
    const summary = document.getElementById("triage-hero-summary");
    if (summary) {
      if ((tc.issues || 0) > 0) {
        const parts = [
          `${tc.critical || 0} ${ti("critical", "critical")}`,
          `${tc.warning || 0} ${ti("warning", "warning")}`,
          `${tc.alarms_firing || 0} ${ti("alarmsFiring", "alarms firing")}`,
          `${tc.dlq_total || 0} ${ti("dlq", "DLQ")}`,
          `${tc.exceptions_1h || 0} ${ti("exceptions1h", "exceptions (1h)")}`,
        ];
        if ((tc.retries_over_1m || 0) > 0) {
          parts.push(`${tc.retries_over_1m} ${ti("retriesOver1m", "retries >60s")}`);
        }
        summary.textContent = parts.join(" · ");
      } else if (overall === "healthy") {
        summary.textContent = ti("allClearSub", "0 active alarms · 0 dead-letter messages · 0 exceptions (1h) · 0 retry delays >60s");
      } else {
        summary.textContent = ti("unavailableSub", "Check Azure Service Bus and Log Analytics credentials.");
      }
    }
    const actions = document.getElementById("triage-hero-actions");
    if (actions) {
      if ((tc.alarms_firing || 0) > 0) {
        actions.innerHTML = `<a href="${escapeHtml(urls.alarms || "/alarms")}" class="btn-dash btn-dash--primary"><i class="bi bi-bell-fill"></i> ${escapeHtml(ti("openAlarms", "Open Alarms"))} (${escapeHtml(tc.alarms_firing)})</a>`;
      } else if ((tc.dlq_total || 0) > 0) {
        actions.innerHTML = `<a href="${escapeHtml(urls.serviceBus || "/service-bus")}" class="btn-dash btn-dash--primary"><i class="bi bi-stack"></i> ${escapeHtml(ti("openServiceBus", "Open Service Bus"))} (${escapeHtml(tc.dlq_total)} ${escapeHtml(ti("dlq", "DLQ"))})</a>`;
      } else if ((tc.exceptions_1h || 0) > 0) {
        actions.innerHTML = `<a href="${escapeHtml(urls.exceptions || "/exceptions")}" class="btn-dash btn-dash--primary"><i class="bi bi-bug-fill"></i> ${escapeHtml(ti("openExceptions", "View Exceptions"))} (${escapeHtml(tc.exceptions_1h)})</a>`;
      } else {
        actions.innerHTML = `<a href="${escapeHtml(urls.flows || "/flows")}" class="btn-dash"><i class="bi bi-diagram-3-fill"></i> ${escapeHtml(ti("viewAllFlows", "View All Flows"))}</a>`;
      }
    }

    // Filter chips
    const chipsWrap = document.getElementById("triage-filter-chips");
    if (chipsWrap) {
      if ((tc.issues || 0) === 0) {
        chipsWrap.style.display = "none";
        if (lastTriageChipsHtml !== "") {
          chipsWrap.innerHTML = "";
          lastTriageChipsHtml = "";
        }
        triageActiveFilter = "all";
      } else {
        const defs = [{ key: "all", label: `${ti("allIssues", "All issues")} (${tc.issues})`, dot: "" }];
        if ((tc.critical || 0) > 0) defs.push({ key: "critical", label: `${ti("criticalLabel", "Critical")} (${tc.critical})`, dot: "red" });
        if ((tc.alarms_attention || 0) > 0) defs.push({ key: "alarms", label: `${ti("alarmsLabel", "Alarms")} (${tc.alarms_attention})`, dot: "amber" });
        if ((tc.dlq_total || 0) > 0) defs.push({ key: "dlq", label: `${ti("dlqLabel", "DLQ")} (${tc.dlq_total})`, dot: "red" });
        if ((tc.retries_over_1m || 0) > 0) defs.push({ key: "retries", label: `${ti("retriesLabel", "Retries")} (${tc.retries_over_1m})`, dot: "amber" });
        if ((tc.exceptions_1h || 0) > 0) defs.push({ key: "exceptions", label: `${ti("exceptionsLabel", "Exceptions")} (${tc.exceptions_1h})`, dot: "cyan" });

        if (!defs.some((d) => d.key === triageActiveFilter)) {
          triageActiveFilter = "all";
        }
        chipsWrap.style.display = "";
        const nextChipsHtml = defs.map((d) => {
          const active = d.key === triageActiveFilter;
          const dotHtml = d.dot ? `<span class="triage-chip-dot triage-chip-dot--${d.dot}" aria-hidden="true"></span>` : "";
          return `<button type="button" class="triage-chip${active ? " active" : ""}" data-triage-filter="${d.key}" aria-pressed="${active ? "true" : "false"}">${dotHtml}${escapeHtml(d.label)}</button>`;
        }).join("");
        if (nextChipsHtml !== lastTriageChipsHtml) {
          chipsWrap.innerHTML = nextChipsHtml;
          lastTriageChipsHtml = nextChipsHtml;
        }
      }
    }

    // Issue feed
    const feedSection = document.getElementById("triage-feed-section");
    const feed = document.getElementById("triage-feed");
    const issues = Array.isArray(triage.issues) ? triage.issues : [];
    if (feedSection && feed) {
      if (issues.length === 0) {
        feedSection.style.display = "none";
        if (lastTriageFeedHtml !== "") {
          feed.innerHTML = "";
          lastTriageFeedHtml = "";
        }
      } else {
        feedSection.style.display = "";
        const nextFeedHtml = issues.map((issue, idx) => renderTriageIssueCard(issue, idx + 1)).join("");
        if (nextFeedHtml !== lastTriageFeedHtml) {
          feed.innerHTML = nextFeedHtml;
          lastTriageFeedHtml = nextFeedHtml;
        }
      }
    }

    // Healthy strip
    const healthyTitle = document.getElementById("triage-healthy-title");
    const healthyChips = document.getElementById("triage-healthy-chips");
    const healthyFlows = Array.isArray(triage.healthy_flows) ? triage.healthy_flows : [];
    if (healthyTitle) {
      const dotClass = (tc.flows_healthy || 0) > 0 ? "healthy" : "unknown";
      const label = (tc.flows_healthy || 0) > 0
        ? `${ti("healthyFlowsTitle", "Healthy Flows")} (${tc.flows_healthy}/${tc.flows_total || 0})`
        : `${ti("otherFlowsTitle", "Other Flows")} (${healthyFlows.length}/${tc.flows_total || 0})`;
      healthyTitle.innerHTML = `<span class="flow-status-dot ${dotClass}"></span> ${escapeHtml(label)}`;
    }
    if (healthyChips) {
      let nextHealthyHtml;
      if (healthyFlows.length === 0) {
        const msg = (tc.flows_total || 0) === 0
          ? ti("noFlowData", "No flow data available — check Azure credentials.")
          : "All flows currently appear in Needs Attention above.";
        nextHealthyHtml = `<span style="font-size:0.8rem;color:var(--text-muted);">${escapeHtml(msg)}</span>`;
      } else {
        const flowsUrl = urls.flows || "/flows";
        nextHealthyHtml = healthyFlows.map((f) => {
          const hCls = ["healthy", "warning", "critical", "unknown"].includes(f.health) ? f.health : "unknown";
          const pauseBadge = f.has_paused_alarm
            ? `<span class="triage-pill triage-pill--info" style="padding:0.05rem 0.4rem;font-size:0.65rem;" title="Alarm paused"><i class="bi bi-pause-fill"></i></span>`
            : "";
          return `<a href="${escapeHtml(flowsUrl)}#flow-${escapeHtml(encodeURIComponent(f.id))}" class="triage-healthy-chip" data-flow-id="${escapeHtml(f.id)}" data-search="${escapeHtml(f.search_text || "")}">` +
                 `<span class="flow-status-dot ${hCls}"></span><span>${escapeHtml(f.label)}</span>` +
                 `<span class="triage-healthy-count">${escapeHtml(f.active || 0)}q</span>${pauseBadge}</a>`;
        }).join("");
      }
      if (nextHealthyHtml !== lastTriageHealthyHtml) {
        healthyChips.innerHTML = nextHealthyHtml;
        lastTriageHealthyHtml = nextHealthyHtml;
      }
    }

    applyTriageFilters();
    restoreTriageFocus(savedFocus);
  }

  if (triageRoot) {
    // Seed expanded state from SSR initial render
    triageRoot.querySelectorAll('[data-triage-toggle][aria-expanded="true"]').forEach((btn) => {
      if (btn.dataset.triageToggle) triageExpandedIds.add(btn.dataset.triageToggle);
    });

    triageRoot.addEventListener("click", (e) => {
      const toggleBtn = e.target.closest("[data-triage-toggle]");
      if (toggleBtn) {
        const issueId = toggleBtn.dataset.triageToggle;
        const drawerId = toggleBtn.getAttribute("aria-controls");
        const drawer = drawerId ? document.getElementById(drawerId) : null;
        if (!drawer) return;
        const isOpen = toggleBtn.getAttribute("aria-expanded") === "true";
        const nextOpen = !isOpen;
        toggleBtn.setAttribute("aria-expanded", String(nextOpen));
        if (nextOpen) {
          drawer.removeAttribute("hidden");
          if (issueId) triageExpandedIds.add(issueId);
        } else {
          drawer.setAttribute("hidden", "");
          if (issueId) triageExpandedIds.delete(issueId);
        }
        const lbl = toggleBtn.querySelector("[data-chevron-label]");
        if (lbl) lbl.textContent = nextOpen ? ti("hide", "Hide") : ti("inspect", "Inspect");
        const icon = toggleBtn.querySelector(".triage-card-chevron i");
        if (icon) icon.className = nextOpen ? "bi bi-chevron-up" : "bi bi-chevron-down";
        return;
      }

      const filterBtn = e.target.closest("[data-triage-filter]");
      if (filterBtn) {
        triageActiveFilter = filterBtn.dataset.triageFilter || "all";
        triageRoot.querySelectorAll("[data-triage-filter]").forEach((btn) => {
          const isActive = btn === filterBtn;
          btn.classList.toggle("active", isActive);
          btn.setAttribute("aria-pressed", String(isActive));
        });
        applyTriageFilters();
      }
    });

    const triageSearch = document.getElementById("triage-flow-search");
    if (triageSearch) {
      triageSearch.addEventListener("input", applyTriageFilters);
    }

    const tpToggle = document.getElementById("throughput-toggle");
    const tpPanel = document.getElementById("throughput-panel");
    if (tpToggle && tpPanel) {
      tpToggle.addEventListener("click", () => {
        const isOpen = tpToggle.getAttribute("aria-expanded") === "true";
        const nextOpen = !isOpen;
        tpToggle.setAttribute("aria-expanded", String(nextOpen));
        if (nextOpen) {
          tpPanel.removeAttribute("hidden");
          if (typeof window.ensureHL7ThroughputLoaded === "function") {
            window.ensureHL7ThroughputLoaded();
          }
        } else {
          tpPanel.setAttribute("hidden", "");
        }
        const lbl = document.getElementById("throughput-toggle-label");
        if (lbl) lbl.textContent = nextOpen ? ti("hideChart", "Collapse") : ti("showChart", "Show chart");
        const icon = document.getElementById("throughput-toggle-icon");
        if (icon) icon.className = nextOpen ? "bi bi-chevron-up ms-1" : "bi bi-chevron-down ms-1";
      });
    }
  }

  /* ------------------------------------------------------------------ */
  /* Clickable overview flow rows                                       */
  /* ------------------------------------------------------------------ */
  document.addEventListener("click", (e) => {
    const row = e.target.closest("tr.flow-row[data-href]");
    if (!row) return;
    if (e.target.closest("a, button, input, select, textarea")) return;
    const selection = window.getSelection ? window.getSelection().toString() : "";
    if (selection) return;
    const href = row.dataset.href;
    if (!href) return;
    if (e.ctrlKey || e.metaKey) {
      window.open(href, "_blank", "noopener");
    } else {
      window.location.href = href;
    }
  });

})();
