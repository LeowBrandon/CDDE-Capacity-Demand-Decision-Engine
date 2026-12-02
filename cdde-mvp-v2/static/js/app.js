/* CDDE MVP v2.0 — Main SPA Application Controller */

import { api, authStore, escapeHtml, fmtMetricValue, fmtNum, fmtRM, fmtSignedRM, showToast } from './api.js';
import {
  renderCapacityWaterfall,
  renderForecastChart,
  renderRolling12WeekChart,
  renderScenarioComparisonChart,
} from './charts.js';
import { state } from './state.js';

const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

function confPill(c) {
  const cls = c === 'Firm' ? 'firm' : (c === 'Probable' ? 'prob' : 'fore');
  return `<span class="pill ${cls}">${escapeHtml(c)}</span>`;
}

function typePill(t) {
  return `<span class="pill ${t === 'Internal' ? 'Internal' : 'External'}">${t === 'Internal' ? 'INT' : 'EXT'}</span>`;
}

function openModal(id) {
  $(`#${id}`)?.classList.add('open');
}

function closeModal(id) {
  $(`#${id}`)?.classList.remove('open');
}

function updateNavBadges(excCount, intakeCount) {
  const eb = $('#badgeExceptions');
  if (eb) {
    eb.textContent = excCount > 0 ? String(excCount) : '';
    eb.style.display = excCount > 0 ? 'inline-block' : 'none';
  }
  const ab = $('#badgeAi');
  if (ab) {
    ab.textContent = intakeCount > 0 ? String(intakeCount) : '';
    ab.style.display = intakeCount > 0 ? 'inline-block' : 'none';
  }
}

/* ---------------- Navigation & Context ---------------- */

export function showView(viewId) {
  state.activeView = viewId;
  $$('.view').forEach((v) => v.classList.toggle('active', v.id === viewId));
  $$('#navBar button').forEach((b) => b.classList.toggle('active', b.dataset.view === viewId));
  if (location.hash !== `#${viewId}`) {
    history.replaceState(null, '', `#${viewId}`);
  }
  refreshActiveView();
}

function refreshActiveView() {
  const loaders = {
    dashboard: loadDashboard,
    demands: loadDemands,
    planning: loadPlanning,
    workbench: loadWorkbench,
    scenario: loadScenarioView,
    forecast: loadForecast,
    exceptions: loadExceptions,
    ai: loadIntake,
    audit: loadAudit,
    kpis: loadKpis,
    settings: loadSettings,
  };
  (loaders[state.activeView] || loadDashboard)();
}

function syncProductSelector() {
  const prods = state.meta?.plant_products?.[state.plant] || state.meta?.products || ['AAC Block'];
  if (!prods.includes(state.product)) {
    state.product = prods[0];
  }
  $('#productSel').innerHTML = prods
    .map((p) => `<option value="${escapeHtml(p)}" ${p === state.product ? 'selected' : ''}>${escapeHtml(p)}</option>`)
    .join('');
}

async function boot() {
  try {
    state.meta = await api('/api/meta');
    $('#todayChip').textContent = `Week of ${state.meta.today}`;
    $('#solverChip').textContent = `Solver: ${state.meta.solver_engine}`;

    $('#plantSel').innerHTML = state.meta.plants
      .map((p) => `<option value="${escapeHtml(p)}" ${p === state.plant ? 'selected' : ''}>${escapeHtml(p)}</option>`)
      .join('');
    syncProductSelector();

    // Populate modal dropdowns
    const plantOpts = state.meta.plants.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join('');
    const prodOpts = state.meta.products.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join('');
    $('#f_plant').innerHTML = plantOpts;
    $('#f_product').innerHTML = prodOpts;
    $('#rv_plant').innerHTML = plantOpts;
    $('#rv_product').innerHTML = prodOpts;

    const hashView = location.hash.replace('#', '');
    if (hashView && $(`#${hashView}.view`)) {
      showView(hashView);
    } else {
      loadDashboard();
    }
  } catch (err) {
    showToast(`Failed to initialize CDDE: ${err.message}`, 'error');
  }
}

/* ---------------- Governance Role Switcher ---------------- */

async function switchRole(role) {
  try {
    const res = await api('/api/auth/demo-role', {
      method: 'POST',
      body: JSON.stringify({ role }),
    });
    authStore.token = res.access_token;
    authStore.role = res.user.role;
    authStore.user = res.user;
    showToast(`Switched governance role: ${res.user.role_label}`, 'success');
    refreshActiveView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 1. Command Center ---------------- */

async function loadDashboard() {
  try {
    const q = new URLSearchParams({
      plant: state.plant,
      product: state.product,
      programme_mode: state.programmeMode,
    });
    const d = await api(`/api/dashboard/today?${q}`);
    updateNavBadges(d.exception_count, d.pending_ai_intake);

    const isConstrained = d.rule.startsWith('Rule 2');
    $('#ruleBanner').innerHTML = `
      <div class="banner ${isConstrained ? 'rule2' : 'rule1'}">
        <span>${escapeHtml(d.rule)} — ${escapeHtml(d.plant)} · ${escapeHtml(d.product)} (Week of ${d.week}) · Planning demand ${fmtNum(d.planning_demand)} m³ vs ${fmtNum(d.capacity)} m³ available.</span>
        <span class="mono small">Shadow Price: ${fmtRM(d.shadow_price)}/m³ · ${d.solve_time_ms} ms</span>
      </div>`;

    const prot = d.recommendation?.total_value || 0;
    $('#dashKpis').innerHTML = [
      { label: 'Available Capacity', val: `${fmtNum(d.capacity)} m³`, sub: `Prod ${fmtNum(d.capacity_breakdown.usable_production)} + Stock ${fmtNum(d.capacity_breakdown.stock_on_hand)} m³`, cls: '' },
      { label: 'Firm Demand', val: `${fmtNum(d.firm_demand)} m³`, sub: `100% committed weight`, cls: '' },
      { label: 'Planning Demand', val: `${fmtNum(d.planning_demand)} m³`, sub: `Raw open demand ${fmtNum(d.raw_demand)} m³`, cls: '' },
      { label: 'Planning Shortage', val: `${fmtNum(d.shortage)} m³`, sub: d.shortage > 0 ? 'Supervisor allocation required' : 'Capacity sufficient', cls: d.shortage > 0 ? 'bad' : 'good' },
      { label: 'Protected Group Value', val: fmtRM(prot), sub: `Margin ${fmtRM(d.recommendation.contribution)} + Prog. ${fmtRM(d.recommendation.programme)}`, cls: 'good' },
    ].map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value ${k.cls}">${k.val}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>`).join('');

    $('#waterfallChart').innerHTML = renderCapacityWaterfall(d.capacity_breakdown);

    const top = (d.recommendation?.allocations || []).slice(0, 6);
    $('#recSummary').innerHTML = top.length
      ? top.map((a, i) => `
          <div class="alert-item ${a.action === 'Defer' ? 'RED' : (a.action === 'Partial' ? 'AMBER' : 'GREEN')}">
            <div>
              <strong>${i + 1}. ${escapeHtml(a.name)}</strong> ${typePill(a.type)} ${confPill(a.confidence)}
              <div class="alert-meta">${fmtNum(a.recommended)} / ${fmtNum(a.remaining_requested)} m³ · <b>${a.action}</b> · Score ${a.score} · ${fmtRM(a.unit_economic_value)}/m³</div>
            </div>
            <div class="alert-right">
              <strong class="num">${fmtRM(a.contribution + a.programme_protected)}</strong>
              <span class="small muted">${a.programme_protected > 0 ? `Prog. ${fmtRM(a.programme_protected)}` : 'Commercial'}</span>
            </div>
          </div>`).join('')
      : '<div class="muted small">No open demand in this capacity bucket.</div>';

    $('#dashExceptions').innerHTML = d.exceptions.length
      ? d.exceptions.map((e) => `
          <div class="alert-item ${e.level}">
            <div>
              <span class="pill ${e.level}">${e.level}</span> <strong>${escapeHtml(e.title)}</strong>
              <div class="alert-meta">${escapeHtml(e.rule)} — ${escapeHtml(e.detail)}</div>
            </div>
            <div class="alert-right">
              <strong class="num">${fmtMetricValue(e.value, e.value_unit)}</strong>
              <button class="btn secondary xs" data-jump-view="${e.action_target}" data-jump-week="${e.week || ''}" data-jump-prod="${escapeHtml(e.product || '')}">Open</button>
            </div>
          </div>`).join('')
      : '<div class="alert-item GREEN"><div><strong>All Clear (GREEN)</strong><div class="alert-meta">No capacity shortages, critical shortfalls, or Rule 6 reviews pending.</div></div></div>';
  } catch (err) {
    showToast(`Dashboard error: ${err.message}`, 'error');
  }
}

/* ---------------- 2. Integrated Demand Register ---------------- */

async function loadDemands() {
  try {
    const q = new URLSearchParams({ plant: state.plant });
    if ($('#fltProduct').value === 'current') q.set('product', state.product);
    if ($('#fltType').value) q.set('demand_type', $('#fltType').value);
    if ($('#fltConf').value) q.set('confidence', $('#fltConf').value);
    if ($('#fltStatus').value) q.set('status', $('#fltStatus').value);
    if ($('#fltText').value.trim()) q.set('search', $('#fltText').value.trim());

    const ds = await api(`/api/demands?${q}`);
    state.demands = ds;
    $('#demandCountChip').textContent = `${ds.length} records`;

    $('#demandTableBody').innerHTML = ds.length
      ? ds.map((r) => `
          <tr>
            <td class="mono">${escapeHtml(r.demand_id)}</td>
            <td>
              <strong>${escapeHtml(r.project_name || r.customer_name)}</strong>
              ${r.project_name && r.customer_name ? `<div class="small muted">${escapeHtml(r.customer_name)}</div>` : ''}
            </td>
            <td>${typePill(r.demand_type)}</td>
            <td>${escapeHtml(r.product)}</td>
            <td class="num">${fmtNum(r.quantity)} m³</td>
            <td class="num">${fmtNum(r.allocated)} m³</td>
            <td>
              <span class="mono">${r.required_date}</span>
              ${r.latest_date ? `<div class="small muted">latest ${r.latest_date} (${r.slack_days}d slack)</div>` : ''}
            </td>
            <td class="num">${fmtRM(r.margin_per_unit)}/m³</td>
            <td>
              ${r.programme_exposure > 0
                ? `<strong>${r.programme_days}d · ${fmtRM(r.programme_exposure)}</strong><div class="small muted">${r.programme_mode}</div>`
                : '<span class="muted">—</span>'}
            </td>
            <td>${confPill(r.confidence)}</td>
            <td><span class="pill ${r.status}">${escapeHtml(r.status)}</span></td>
            <td class="small muted">${escapeHtml(r.source_type)}</td>
            <td style="white-space:nowrap">
              <button class="btn secondary xs" data-edit-demand="${escapeHtml(r.demand_id)}">Edit</button>
              <button class="btn secondary xs" data-del-demand="${escapeHtml(r.demand_id)}">Delete</button>
            </td>
          </tr>`).join('')
      : '<tr><td colspan="13" class="muted" style="text-align:center;padding:20px">No demand records match the current filters.</td></tr>';
  } catch (err) {
    showToast(`Failed to load demands: ${err.message}`, 'error');
  }
}

function openDemandModal(demandId = null) {
  state.editDemandId = demandId;
  $('#demandModalTitle').textContent = demandId ? `Edit Demand — ${demandId}` : 'Add Demand Record';

  // Always reset all inputs cleanly first (fixes v1.0 stale form bug!)
  $('#f_type').value = 'External';
  $('#f_plant').value = state.plant;
  $('#f_product').value = state.product;
  $('#f_customer').value = '';
  $('#f_project').value = '';
  $('#f_qty').value = '';
  $('#f_min_commit').value = '0';
  $('#f_min_batch').value = '0';
  $('#f_date').value = state.meta?.today || '';
  $('#f_latest').value = '';
  $('#f_margin').value = '110';
  $('#f_op_pen').value = '0';
  $('#f_conf').value = 'Firm';
  $('#f_days').value = '0';
  $('#f_cost').value = '0';
  $('#f_pmode').value = 'proportional';
  $('#f_urg').value = '70';
  $('#f_ctr').value = '70';

  if (demandId) {
    const r = state.demands.find((x) => x.demand_id === demandId);
    if (r) {
      $('#f_type').value = r.demand_type;
      $('#f_plant').value = r.plant;
      $('#f_product').value = r.product;
      $('#f_customer').value = r.customer_name || '';
      $('#f_project').value = r.project_name || '';
      $('#f_qty').value = r.quantity;
      $('#f_min_commit').value = r.min_commitment || 0;
      $('#f_min_batch').value = r.min_batch_size || 0;
      $('#f_date').value = r.required_date;
      $('#f_latest').value = r.latest_date || '';
      $('#f_margin').value = r.margin_per_unit;
      $('#f_op_pen').value = r.operational_penalty || 0;
      $('#f_conf').value = r.confidence;
      $('#f_days').value = r.programme_days;
      $('#f_cost').value = r.programme_cost_per_day;
      $('#f_pmode').value = r.programme_mode || 'proportional';
      $('#f_urg').value = r.urgency_score;
      $('#f_ctr').value = r.contractual_priority;
    }
  }
  openModal('demandModal');
}

async function saveDemand() {
  const qty = Number($('#f_qty').value);
  if (!qty || qty <= 0) {
    $('#f_qty').classList.add('invalid');
    showToast('Quantity must be greater than 0.', 'warn');
    return;
  }
  $('#f_qty').classList.remove('invalid');

  const payload = {
    demand_type: $('#f_type').value,
    customer_name: $('#f_customer').value.trim(),
    project_name: $('#f_project').value.trim(),
    plant: $('#f_plant').value,
    product: $('#f_product').value,
    quantity: qty,
    min_commitment: Number($('#f_min_commit').value || 0),
    min_batch_size: Number($('#f_min_batch').value || 0),
    required_date: $('#f_date').value,
    latest_date: $('#f_latest').value || null,
    margin_per_unit: Number($('#f_margin').value || 0),
    operational_penalty: Number($('#f_op_pen').value || 0),
    programme_days: Number($('#f_days').value || 0),
    programme_cost_per_day: Number($('#f_cost').value || 0),
    programme_mode: $('#f_pmode').value,
    urgency_score: Number($('#f_urg').value || 50),
    contractual_priority: Number($('#f_ctr').value || 50),
    confidence: $('#f_conf').value,
    source_type: 'Manual',
  };

  try {
    if (state.editDemandId) {
      await api(`/api/demands/${encodeURIComponent(state.editDemandId)}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      showToast(`Demand ${state.editDemandId} updated.`, 'success');
    } else {
      const res = await api('/api/demands', { method: 'POST', body: JSON.stringify(payload) });
      const warnMsg = res.duplicate_warnings?.length ? ` (Note: possible duplicate of ${res.duplicate_warnings[0].demand_id})` : '';
      showToast(`Demand ${res.demand_id} created.${warnMsg}`, res.duplicate_warnings?.length ? 'warn' : 'success');
    }
    closeModal('demandModal');
    loadDemands();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function deleteDemand(demandId) {
  try {
    await api(`/api/demands/${encodeURIComponent(demandId)}`, { method: 'DELETE' });
    showToast(`Deleted demand ${demandId}.`, 'info');
    loadDemands();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 3. 12-Week Rolling Planning ---------------- */

async function loadPlanning() {
  try {
    const q = new URLSearchParams({ plant: state.plant, product: state.product });
    const data = await api(`/api/dashboard/12-week?${q}`);
    state.rolling = data;
    const cw = data.confidence_weights;

    $('#planningWeightsNote').textContent =
      `Confidence weights (live from Settings): Firm ${Math.round(cw.Firm * 100)}% · Probable ${Math.round(cw.Probable * 100)}% · Forecast ${Math.round(cw.Forecast * 100)}%`;

    $('#rollingChart').innerHTML = renderRolling12WeekChart(data.weeks, state.selWeekIdx);
    $$('#rollingChart .svg-week-col').forEach((g) => {
      g.addEventListener('click', () => {
        const idx = Number(g.dataset.weekIdx);
        state.selWeekIdx = state.selWeekIdx === idx ? null : idx;
        renderPlanningCardsAndDetail();
      });
    });

    renderPlanningCardsAndDetail();
  } catch (err) {
    showToast(`Planning load error: ${err.message}`, 'error');
  }
}

function renderPlanningCardsAndDetail() {
  const data = state.rolling;
  if (!data) return;
  const cw = data.confidence_weights;

  $('#rollingChart').innerHTML = renderRolling12WeekChart(data.weeks, state.selWeekIdx);
  $$('#rollingChart .svg-week-col').forEach((g) => {
    g.addEventListener('click', () => {
      const idx = Number(g.dataset.weekIdx);
      state.selWeekIdx = state.selWeekIdx === idx ? null : idx;
      renderPlanningCardsAndDetail();
    });
  });

  $('#weekCards').innerHTML = data.weeks.map((w, idx) => {
    const cap = Math.max(w.available, 1);
    const fPct = Math.min(100, (w.firm / cap) * 100);
    const pPct = Math.min(100 - fPct, (w.probable / cap) * 100);
    const foPct = Math.min(100 - fPct - pPct, (w.forecast / cap) * 100);
    return `
      <div class="week-card ${state.selWeekIdx === idx ? 'selected' : ''}" data-week-card="${idx}">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <strong>W${idx + 1} · ${w.week}</strong>
          <span class="pill ${w.risk}"><span class="risk-dot ${w.risk}"></span>${w.risk}</span>
        </div>
        <div class="small muted" style="margin-top:4px">Avail. <strong style="color:var(--text)">${fmtNum(w.available)} m³</strong> · Plan <strong style="color:var(--text)">${fmtNum(w.planning)} m³</strong></div>
        <div class="stack-bar">
          <div class="seg-firm" style="width:${fPct.toFixed(1)}%"></div>
          <div class="seg-prob" style="width:${pPct.toFixed(1)}%"></div>
          <div class="seg-fore" style="width:${foPct.toFixed(1)}%"></div>
        </div>
        <div style="display:flex;justify-content:space-between" class="small muted">
          <span>${w.utilisation_pct.toFixed(0)}% util</span>
          <span>${w.shortfall > 0 ? `<b class="bad">−${fmtNum(w.shortfall)} m³</b>` : `${w.demand_count} orders`}</span>
        </div>
      </div>`;
  }).join('');

  $$('[data-week-card]').forEach((el) => {
    el.addEventListener('click', () => {
      const idx = Number(el.dataset.weekCard);
      state.selWeekIdx = state.selWeekIdx === idx ? null : idx;
      renderPlanningCardsAndDetail();
    });
  });

  const detailEl = $('#weekDetailCard');
  if (state.selWeekIdx !== null && data.weeks[state.selWeekIdx]) {
    const w = data.weeks[state.selWeekIdx];
    detailEl.style.display = 'block';
    detailEl.innerHTML = `
      <div class="card-head">
        <h3 class="card-title">Week ${state.selWeekIdx + 1} (${w.week} to ${w.week_end}) — Why is ${escapeHtml(w.product)} ${w.risk}?</h3>
        <button class="btn sm" id="btnJumpToWeekWb">Open W${state.selWeekIdx + 1} in Allocation Workbench</button>
      </div>
      <div class="grid grid-4" style="margin-bottom:12px">
        <div class="kpi-card"><div class="kpi-label">Available Capacity</div><div class="kpi-value">${fmtNum(w.available)} m³</div><div class="kpi-sub">Stock on hand: ${fmtNum(w.stock_on_hand)} m³</div></div>
        <div class="kpi-card"><div class="kpi-label">Firm (${Math.round(cw.Firm * 100)}%)</div><div class="kpi-value">${fmtNum(w.firm)} m³</div><div class="kpi-sub">Raw ${fmtNum(w.firm_raw)} m³</div></div>
        <div class="kpi-card"><div class="kpi-label">Probable (${Math.round(cw.Probable * 100)}%)</div><div class="kpi-value">${fmtNum(w.probable)} m³</div><div class="kpi-sub">Raw ${fmtNum(w.probable_raw)} m³</div></div>
        <div class="kpi-card"><div class="kpi-label">Forecast (${Math.round(cw.Forecast * 100)}%)</div><div class="kpi-value">${fmtNum(w.forecast)} m³</div><div class="kpi-sub">Raw ${fmtNum(w.forecast_raw)} m³</div></div>
      </div>
      <div class="small">
        ${w.shortfall > 0 ? `<strong class="bad">Potential shortage: ${fmtNum(w.shortfall)} m³.</strong> ` : `<strong class="good">Spare capacity: ${fmtNum(Math.max(0, w.available - w.planning))} m³.</strong> `}
        ${w.deferrable_qty > 0 ? `<b>${fmtNum(w.deferrable_qty)} m³</b> has slack to shift into next week without breaching latest acceptable dates. ` : ''}
        ${w.largest_risk
          ? `Largest programme risk: <b>${escapeHtml(w.largest_risk.name)}</b> (${fmtNum(w.largest_risk.quantity)} m³, <b>${fmtRM(w.largest_risk.programme_exposure)}</b> exposure).`
          : 'No downstream programme delay exposure recorded in this week.'}
      </div>`;
    $('#btnJumpToWeekWb').addEventListener('click', () => {
      state.bucketDate = w.week;
      showView('workbench');
    });
  } else {
    detailEl.style.display = 'none';
  }
}

/* ---------------- 4. Allocation Workbench ---------------- */

async function loadWorkbench() {
  try {
    const caps = await api(`/api/capacity?plant=${encodeURIComponent(state.plant)}&product=${encodeURIComponent(state.product)}`);
    if (!caps.length) {
      $('#wbBanner').innerHTML = '<div class="muted">No capacity buckets configured for this plant & product.</div>';
      return;
    }
    if (!state.bucketDate || !caps.some((b) => b.production_date === state.bucketDate)) {
      state.bucketDate = caps[0].production_date;
    }
    $('#bucketSel').innerHTML = caps
      .map((b, i) => `<option value="${b.production_date}" ${b.production_date === state.bucketDate ? 'selected' : ''}>W${i + 1} · ${b.production_date} · ${fmtNum(b.available)} m³ avail</option>`)
      .join('');
    $('#progModeSel').value = state.programmeMode;
    await runAllocation();
  } catch (err) {
    showToast(`Workbench error: ${err.message}`, 'error');
  }
}

async function runAllocation() {
  const pd = $('#bucketSel').value || state.bucketDate;
  if (!pd) return;
  state.bucketDate = pd;
  state.programmeMode = $('#progModeSel').value;
  try {
    const q = new URLSearchParams({
      plant: state.plant,
      product: state.product,
      production_date: pd,
      programme_mode: state.programmeMode,
    });
    const a = await api(`/api/allocation/run?${q}`, { method: 'POST' });
    state.allocResult = a;

    const isConstrained = a.rule.startsWith('Rule 2');
    $('#wbBanner').innerHTML = `
      <div class="banner ${isConstrained ? 'rule2' : 'rule1'}">
        <span>${escapeHtml(a.rule)} · Engine: <b>${escapeHtml(a.solver_engine)}</b> (${a.solve_time_ms} ms) · Mode: <b>${escapeHtml(a.programme_mode)}</b></span>
        <span class="mono small">Rule 4 Forecast Cap: ${fmtNum(a.forecast_allocated_m3)} / ${fmtNum(a.forecast_cap_m3)} m³ · Shadow Price: ${fmtRM(a.shadow_price)}/m³</span>
      </div>`;

    $('#wbKpis').innerHTML = [
      { label: 'Available Capacity', val: `${fmtNum(a.capacity)} m³`, sub: `Allocated: ${fmtNum(a.allocated_total)} m³` },
      { label: 'Contribution Captured', val: fmtRM(a.contribution), sub: 'Direct commercial margin' },
      { label: 'Programme Protected', val: fmtRM(a.programme), sub: 'Avoided downstream delay' },
      { label: 'Total Group Value', val: fmtRM(a.total_value), sub: `Optimal: ${a.optimal ? 'Proven Global' : 'Feasible'}`, cls: 'good' },
      { label: 'Marginal Shadow Price', val: `${fmtRM(a.shadow_price)}/m³`, sub: 'Value of +1 m³ extra capacity' },
    ].map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value ${k.cls || ''}">${k.val}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>`).join('');

    $('#allocTableBody').innerHTML = a.allocations.length
      ? a.allocations.map((x, idx) => `
          <tr>
            <td class="num">${idx + 1}</td>
            <td>
              <strong>${escapeHtml(x.name)}</strong>
              <div class="small muted mono">${escapeHtml(x.demand_id)} · due ${x.required_date}${x.can_defer_safely ? ' · <span style="color:var(--primary)">slack OK</span>' : ''}</div>
            </td>
            <td>${typePill(x.type)} ${confPill(x.confidence)}</td>
            <td class="num">${fmtNum(x.remaining_requested)} m³${x.already_allocated > 0 ? `<div class="small muted">${fmtNum(x.already_allocated)} committed</div>` : ''}</td>
            <td class="num"><strong>${fmtNum(x.recommended)} m³</strong>${x.shortfall > 0 ? `<div class="small bad">−${fmtNum(x.shortfall)} short</div>` : ''}</td>
            <td class="num">${fmtRM(x.contribution)}<div class="small muted">${fmtRM(x.margin)}/m³</div></td>
            <td class="num">${x.programme_potential > 0
              ? `<strong>${fmtRM(x.programme_protected)}</strong><div class="small muted">of ${fmtRM(x.programme_potential)} (${x.programme_mode})</div>`
              : '<span class="muted">—</span>'}</td>
            <td class="num"><strong>${x.score}</strong><div class="small muted">${fmtRM(x.expected_unit_value)}/m³</div></td>
            <td><span class="pill ${x.action}">${x.action}</span></td>
            <td style="white-space:nowrap">
              <button class="btn secondary xs" data-why-id="${escapeHtml(x.demand_id)}">Why?</button>
              <button class="btn secondary xs" data-override-id="${escapeHtml(x.demand_id)}">Override</button>
            </td>
          </tr>`).join('')
      : '<tr><td colspan="10" class="muted" style="text-align:center;padding:20px">All demands in this bucket are fulfilled or closed.</td></tr>';
  } catch (err) {
    showToast(`Allocation run failed: ${err.message}`, 'error');
  }
}

function openExplainDrawer(demandId) {
  const item = state.allocResult?.allocations?.find((x) => x.demand_id === demandId);
  if (!item) return;
  const sb = item.score_breakdown;
  const w = sb.weighted;
  $('#drawerTitle').textContent = `Decision Explainability — ${item.name}`;
  $('#drawerBody').innerHTML = `
    <div class="alert-item ${item.action === 'Allocate' ? 'GREEN' : (item.action === 'Partial' ? 'AMBER' : 'RED')}">
      <div>
        <strong>Recommendation: ${item.action.toUpperCase()} ${fmtNum(item.recommended)} / ${fmtNum(item.remaining_requested)} m³</strong>
        <div class="alert-meta">${escapeHtml(item.why)}</div>
      </div>
    </div>
    <h4 style="margin:16px 0 8px;font-size:13px;text-transform:uppercase;color:var(--muted)">Economic Valuation Breakdown</h4>
    <table>
      <tbody>
        <tr><td>Direct Contribution (${fmtRM(item.margin)} − ${fmtRM(item.operational_penalty)} op. penalty)</td><td class="num"><strong>${fmtRM(item.contribution)}</strong></td></tr>
        <tr><td>Avoided Programme Exposure (${item.programme_mode})</td><td class="num"><strong>${fmtRM(item.programme_protected)}</strong></td></tr>
        <tr><td>Unmitigated Programme At Risk</td><td class="num ${item.programme_at_risk > 0 ? 'bad' : ''}">${fmtRM(item.programme_at_risk)}</td></tr>
        <tr><td>Unit Economic Value (Unweighted / Confidence-Adjusted)</td><td class="num">${fmtRM(item.unit_economic_value)} / ${fmtRM(item.expected_unit_value)} /m³</td></tr>
        <tr><td>Plant Marginal Capacity Shadow Price</td><td class="num">${fmtRM(state.allocResult.shadow_price)}/m³</td></tr>
      </tbody>
    </table>
    <h4 style="margin:18px 0 8px;font-size:13px;text-transform:uppercase;color:var(--muted)">Priority Score Factors (Total: ${sb.score} / 100)</h4>
    ${[
      ['Contribution Margin', sb.margin_pts, w.margin, '#1b56c4'],
      ['Programme Impact', sb.programme_pts, w.programme, '#117a4b'],
      ['Delivery Urgency', sb.urgency_pts, w.urgency, '#c97e00'],
      ['Contractual Commitment', sb.contractual_pts, w.contractual, '#4c6ef5'],
    ].map(([lbl, raw, wt, col]) => `
      <div style="margin-bottom:10px">
        <div style="display:flex;justify-content:space-between" class="small">
          <span>${lbl}</span><span class="num"><b>+${wt}</b> pts (raw ${raw}/100)</span>
        </div>
        <div class="conf-bar" style="height:7px"><div style="width:${Math.min(100, raw)}%;background:${col}"></div></div>
      </div>`).join('')}
    ${sb.penalty_pts > 0 ? `<div class="small bad">Operational Changeover Penalty: −${sb.penalty_pts} pts</div>` : ''}
    <div style="margin-top:18px;display:flex;gap:8px">
      <button class="btn" id="drawerOverrideBtn">Override Allocation</button>
      <button class="btn secondary" id="drawerCloseBtn">Close</button>
    </div>`;
  $('#drawerBackdrop').classList.add('open');
  $('#drawerOverrideBtn').onclick = () => {
    $('#drawerBackdrop').classList.remove('open');
    openOverrideModal(demandId);
  };
  $('#drawerCloseBtn').onclick = () => $('#drawerBackdrop').classList.remove('open');
}

function openOverrideModal(demandId) {
  const item = state.allocResult?.allocations?.find((x) => x.demand_id === demandId);
  if (!item) return;
  state.overrideDemandId = demandId;
  $('#ovDemandName').textContent = `${item.name} (${item.demand_id})`;
  $('#ovRecInfo').textContent = `${fmtNum(item.recommended)} m³ (requested ${fmtNum(item.quantity)} m³)`;
  $('#ovActual').value = item.recommended;
  $('#ovActual').max = item.quantity;
  $('#ovReasonSel').value = '';
  $('#ovReason').value = '';
  $('#ovReason').classList.remove('invalid');
  $('#ovAllowOver').checked = false;
  updateOverridePreview();
  openModal('overrideModal');
}

function updateOverridePreview() {
  const item = state.allocResult?.allocations?.find((x) => x.demand_id === state.overrideDemandId);
  if (!item) return;
  const act = Math.max(0, Number($('#ovActual').value || 0));
  const diff = act - item.recommended;
  const estDelta = diff * item.unit_economic_value;
  $('#ovPreview').innerHTML = `
    Estimated economic delta: <strong class="${estDelta >= 0 ? 'good' : 'bad'}">${fmtSignedRM(estDelta)}</strong>
    ${Math.abs(estDelta) >= 100000 ? ' · <span class="pill RED">Will trigger Rule 6 Cross-Functional Review</span>' : ''}`;
}

async function submitOverride() {
  const reason = $('#ovReason').value.trim();
  if (!reason) {
    $('#ovReason').classList.add('invalid');
    $('#ovReason').focus();
    showToast('Rule 5: A mandatory reason is required for every override.', 'warn');
    return;
  }
  $('#ovReason').classList.remove('invalid');
  try {
    const res = await api('/api/allocation/override', {
      method: 'POST',
      body: JSON.stringify({
        demand_id: state.overrideDemandId,
        actual: Number($('#ovActual').value || 0),
        reason,
        user: $('#ovUser').value.trim() || authStore.user?.username || 'demo-supervisor',
        plant: state.plant,
        product: state.product,
        production_date: state.bucketDate,
        allow_over_capacity: $('#ovAllowOver').checked,
      }),
    });
    closeModal('overrideModal');
    showToast(
      res.review_required
        ? `Override recorded (${fmtSignedRM(res.delta_value)}). Rule 6 Cross-Functional Review triggered!`
        : `Override recorded (${fmtSignedRM(res.delta_value)}).`,
      res.review_required ? 'warn' : 'success',
      5000
    );
    await runAllocation();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function approveFullRecommendation() {
  try {
    const res = await api('/api/allocation/approve', {
      method: 'POST',
      body: JSON.stringify({
        plant: state.plant,
        product: state.product,
        production_date: state.bucketDate,
        user: authStore.user?.username || 'demo-supervisor',
      }),
    });
    showToast(
      res.accepted > 0
        ? `Committed ${res.accepted} allocations (${fmtNum(res.committed_added_m3)} m³) to production & audit trail.`
        : 'All items in this recommendation were already accepted (idempotent).',
      'success'
    );
    await loadWorkbench();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 5. Scenario Simulator ---------------- */

async function loadScenarioView() {
  try {
    const q = new URLSearchParams({
      plant: state.plant,
      product: state.product,
      programme_mode: state.programmeMode,
    });
    if (state.bucketDate) q.set('production_date', state.bucketDate);
    const data = await api(`/api/scenario/presets?${q}`);
    state.presets = data;

    // Render preset buttons + side-by-side chart immediately!
    $('#presetButtons').innerHTML = data.presets.map((p, idx) => `
      <button class="btn ${idx === 0 ? '' : 'secondary'} sm" data-apply-preset="${idx}">${escapeHtml(p.name)}</button>
    `).join('');
    $$('[data-apply-preset]').forEach((btn) => {
      btn.addEventListener('click', () => applyScenarioPreset(Number(btn.dataset.applyPreset)));
    });

    // Build slider inputs using optimal preset demands
    const opt = data.presets[0];
    $('#scenarioCapLabel').textContent = `${fmtNum(data.capacity)} m³ available (${data.product} · ${data.production_date})`;
    $('#scenarioInputs').innerHTML = opt.details.map((d) => `
      <div class="scenario-row">
        <div>
          <strong>${escapeHtml(d.name)}</strong> ${typePill(d.type)} ${confPill(d.confidence)}
          <div class="small muted">Requested ${fmtNum(d.requested)} m³</div>
        </div>
        <input type="range" min="0" max="${d.requested}" step="10" value="${d.allocated}" data-slider-for="${escapeHtml(d.demand_id)}">
        <input type="number" min="0" max="${d.requested}" value="${d.allocated}" id="sc_${escapeHtml(d.demand_id)}" class="inline-num">
      </div>`).join('');

    // Wire slider <-> number input sync + live capacity meter
    $$('[data-slider-for]').forEach((sl) => {
      const did = sl.dataset.sliderFor;
      const num = $(`#sc_${did}`);
      sl.addEventListener('input', () => { num.value = sl.value; updateScenarioMeter(); });
      num.addEventListener('input', () => { sl.value = num.value; updateScenarioMeter(); });
    });

    updateScenarioMeter();
    renderScenarioComparison(data.presets);
    loadScenarioHistory();
  } catch (err) {
    showToast(`Scenario load error: ${err.message}`, 'error');
  }
}

function applyScenarioPreset(idx) {
  const preset = state.presets?.presets?.[idx];
  if (!preset) return;
  Object.entries(preset.allocations || {}).forEach(([did, qty]) => {
    const num = $(`#sc_${did}`);
    const sl = $(`[data-slider-for="${did}"]`);
    if (num) num.value = qty;
    if (sl) sl.value = qty;
  });
  $('#scenarioName').value = preset.name;
  updateScenarioMeter();
  runCustomScenario();
}

function updateScenarioMeter() {
  if (!state.presets) return;
  let total = 0;
  $$('#scenarioInputs input[type="number"]').forEach((i) => { total += Number(i.value || 0); });
  const cap = state.presets.capacity;
  const over = total > cap + 1e-4;
  $('#scenarioMeter').innerHTML = `
    Total allocated: <strong class="${over ? 'bad' : 'good'}">${fmtNum(total)} / ${fmtNum(cap)} m³</strong>
    ${over ? `<span class="pill RED">Over capacity by ${fmtNum(total - cap)} m³</span>` : ''}`;
}

function renderScenarioComparison(list) {
  $('#scenarioChart').innerHTML = renderScenarioComparisonChart(list);
}

async function runCustomScenario() {
  const allocations = {};
  $$('#scenarioInputs input[type="number"]').forEach((i) => {
    allocations[i.id.slice(3)] = Number(i.value || 0);
  });
  try {
    const res = await api('/api/scenario/run', {
      method: 'POST',
      body: JSON.stringify({
        name: $('#scenarioName').value.trim() || 'Custom What-If Scenario',
        plant: state.presets.plant,
        product: state.presets.product,
        production_date: state.presets.production_date,
        allocations,
        programme_mode: state.programmeMode,
      }),
    });
    state.lastScenario = res;
    const d = res.delta;
    $('#scenarioResultBox').innerHTML = `
      <div class="grid grid-3" style="margin-bottom:10px">
        <div class="kpi-card"><div class="kpi-label">Contribution</div><div class="kpi-value">${fmtRM(res.contribution)}</div><div class="kpi-sub">${fmtSignedRM(d.contribution)} vs optimal</div></div>
        <div class="kpi-card"><div class="kpi-label">Programme Protected</div><div class="kpi-value">${fmtRM(res.programme)}</div><div class="kpi-sub">${fmtSignedRM(d.programme)} vs optimal</div></div>
        <div class="kpi-card"><div class="kpi-label">Net Impact vs Optimal</div><div class="kpi-value ${d.total_value >= 0 ? 'good' : 'bad'}">${fmtSignedRM(d.total_value)}</div><div class="kpi-sub">Total value ${fmtRM(res.total_value)}</div></div>
      </div>
      ${res.forecast_cap_exceeded_m3 > 0 ? `<div class="alert-item AMBER"><div><strong>Rule 4 Forecast Cap Warning</strong><div class="alert-meta">This scenario allocates ${fmtNum(res.forecast_allocated_m3)} m³ to speculative Forecast demand (exceeds cap by ${fmtNum(res.forecast_cap_exceeded_m3)} m³). Risk-adjusted value: ${fmtRM(res.expected_total_value)}.</div></div></div>` : ''}
      ${res.programme_at_risk > 0 ? `<div class="alert-item RED"><div><strong>Unmitigated Programme Exposure</strong><div class="alert-meta">This scenario leaves ${fmtRM(res.programme_at_risk)} of downstream project delay exposed.</div></div></div>` : ''}`;

    const presetsList = state.presets?.presets || [];
    const alreadyInPresets = presetsList.some((p) => p.name === res.name);
    const chartList = alreadyInPresets ? presetsList : [...presetsList, res];
    renderScenarioComparison(chartList);
    loadScenarioHistory();
    showToast(`Scenario evaluated (${fmtSignedRM(d.total_value)} vs optimal).`, d.total_value < 0 ? 'warn' : 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function loadScenarioHistory() {
  try {
    const rows = await api(`/api/scenario/history?plant=${encodeURIComponent(state.plant)}`);
    $('#scenarioHistoryBody').innerHTML = rows.length
      ? rows.map((r) => `
          <tr>
            <td class="mono small">${r.run_time.replace('T', ' ').slice(0, 16)}</td>
            <td><strong>${escapeHtml(r.name)}</strong><div class="small muted">${escapeHtml(r.product)} · ${r.production_date}</div></td>
            <td class="num">${fmtRM(r.contribution)}</td>
            <td class="num">${fmtRM(r.programme)}</td>
            <td class="num"><strong>${fmtRM(r.total_value)}</strong></td>
            <td class="num ${r.vs_recommendation >= 0 ? 'good' : 'bad'}"><strong>${fmtSignedRM(r.vs_recommendation)}</strong></td>
          </tr>`).join('')
      : '<tr><td colspan="6" class="muted" style="text-align:center">Run a scenario above to save and compare trade-offs.</td></tr>';
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 6. Demand Forecasting ---------------- */

async function loadForecast() {
  try {
    const q = new URLSearchParams({ plant: state.plant, product: state.product });
    const fc = await api(`/api/forecast?${q}`);
    const acc = fc.accuracy;

    $('#forecastKpis').innerHTML = [
      { label: 'Historical Baseline (EWMA)', val: `${fmtNum(acc.ewma_baseline_m3)} m³/wk`, sub: `${acc.weeks_measured} weeks measured` },
      { label: 'Historical WAPE Error', val: `${acc.wape_pct}%`, sub: `MAPE: ${acc.mape_pct}%`, cls: acc.wape_pct <= 10 ? 'good' : 'warn' },
      { label: 'Residual Volatility (σ)', val: `±${fmtNum(acc.residual_sigma_m3)} m³`, sub: 'Used for 80% & 95% CI bands' },
      { label: 'Abnormal Spikes Detected', val: String(fc.anomalies.length), sub: fc.anomalies.length ? 'Review capacity plan' : 'No spikes above threshold', cls: fc.anomalies.length ? 'warn' : 'good' },
    ].map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value ${k.cls || ''}">${k.val}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>`).join('');

    $('#forecastChart').innerHTML = renderForecastChart(fc.projections);
    $('#forecastTableBody').innerHTML = fc.projections.map((p) => `
      <tr>
        <td><strong>W${p.week_index}</strong> <span class="mono small muted">${p.week}</span></td>
        <td class="num">${fmtNum(p.available_capacity)} m³</td>
        <td class="num">${fmtNum(p.registered_planning)} m³</td>
        <td class="num">${fmtNum(p.seasonal_baseline)} m³ <span class="small muted">(×${p.seasonality_idx})</span></td>
        <td class="num"><strong>${fmtNum(p.forecast)} m³</strong></td>
        <td class="num small">${fmtNum(p.ci80_low)} – ${fmtNum(p.ci80_high)}</td>
        <td class="num small">${fmtNum(p.ci95_low)} – ${fmtNum(p.ci95_high)}</td>
        <td>
          ${p.is_spike ? `<span class="pill AMBER">Spike +${p.spike_pct.toFixed(0)}%</span>` : ''}
          ${p.exceeds_capacity ? '<span class="pill RED">Over Cap</span>' : '<span class="pill GREEN">Within Cap</span>'}
        </td>
      </tr>`).join('');
  } catch (err) {
    showToast(`Forecast error: ${err.message}`, 'error');
  }
}

/* ---------------- 7. Exception Center ---------------- */

async function loadExceptions() {
  try {
    const level = $('#fltExcLevel').value;
    const q = new URLSearchParams({ plant: state.plant });
    if (level) q.set('level', level);
    const items = await api(`/api/exceptions?${q}`);
    updateNavBadges(items.length, Number($('#badgeAi')?.textContent || 0));

    $('#exceptionList').innerHTML = items.length
      ? items.map((e) => `
          <div class="alert-item ${e.level}">
            <div>
              <span class="pill ${e.level}">${e.level}</span>
              <strong>${escapeHtml(e.title)}</strong>
              <span class="small muted">· ${escapeHtml(e.rule)}</span>
              <div class="alert-meta">${escapeHtml(e.detail)}</div>
            </div>
            <div class="alert-right">
              <strong class="num">${fmtMetricValue(e.value, e.value_unit)}</strong>
              <div style="display:flex;gap:6px">
                ${e.audit_id
                  ? `<button class="btn danger xs" data-resolve-audit="${e.audit_id}">Resolve Review</button>`
                  : `<button class="btn secondary xs" data-jump-view="${e.action_target}" data-jump-week="${e.week || ''}" data-jump-prod="${escapeHtml(e.product || '')}">Investigate</button>`}
              </div>
            </div>
          </div>`).join('')
      : '<div class="alert-item GREEN"><div><strong>Zero Active Exceptions</strong><div class="alert-meta">All capacity, programme, confidence, and governance checks are GREEN.</div></div></div>';
  } catch (err) {
    showToast(`Exception Center error: ${err.message}`, 'error');
  }
}

function openRule6ReviewModal(auditId) {
  state.reviewAuditId = auditId;
  $('#r6AuditId').textContent = `#${auditId}`;
  $('#r6Decision').value = 'Approved';
  $('#r6Notes').value = '';
  openModal('rule6Modal');
}

async function submitRule6Resolution() {
  const notes = $('#r6Notes').value.trim();
  if (notes.length < 3) {
    showToast('Please enter review justification notes (min 3 characters).', 'warn');
    return;
  }
  try {
    const res = await api(`/api/allocation/review/${state.reviewAuditId}`, {
      method: 'POST',
      body: JSON.stringify({
        decision: $('#r6Decision').value,
        notes,
        reviewer: authStore.user?.username || 'review-committee',
      }),
    });
    closeModal('rule6Modal');
    showToast(`Rule 6 Review #${res.audit_id} marked ${res.review_status}.`, 'success');
    refreshActiveView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 8. AI & Document Intake ---------------- */

async function extractAiText() {
  const text = $('#aiText').value.trim();
  if (!text) {
    showToast('Paste a WhatsApp message, email, or dispatch note first.', 'warn');
    return;
  }
  try {
    const res = await api('/api/ai/extract', {
      method: 'POST',
      body: JSON.stringify({ text, source_type: $('#aiSourceType').value, default_plant: state.plant }),
    });
    const ext = res.extracted;
    const fc = res.field_confidence || {};
    const cands = res.candidates || {};

    $('#aiResult').innerHTML = `
      <div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <span class="pill AMBER">Pending Human Validation (#${res.id})</span>
          <span class="small muted">Engine: ${escapeHtml(res.engine)} · Overall ${Math.round(res.confidence * 100)}%</span>
        </div>
        ${res.duplicate_warning ? `<div class="alert-item RED"><div><strong>Duplicate Warning</strong><div class="alert-meta">${escapeHtml(res.duplicate_warning)}</div></div></div>` : ''}
        ${(res.review_flags || []).length ? `<div class="alert-item AMBER"><div><strong>Review Required (Proposal Sec 43)</strong><div class="alert-meta">${res.review_flags.map(escapeHtml).join('<br>')}</div></div></div>` : ''}
        <div class="conf-grid">
          ${Object.entries(fc).map(([k, v]) => {
            const pct = Math.round(v * 100);
            const col = pct >= 85 ? 'var(--green)' : (pct >= 70 ? 'var(--amber)' : 'var(--red)');
            return `<div class="conf-cell">
              <div style="display:flex;justify-content:space-between" class="small"><span>${escapeHtml(k)}</span><strong style="color:${col}">${pct}%</strong></div>
              <div class="conf-bar"><div style="width:${pct}%;background:${col}"></div></div>
            </div>`;
          }).join('')}
        </div>
        ${cands.product ? `<div class="small" style="margin:8px 0">Product disambiguation candidates: ${cands.product.map((c) => `<span class="pill prob">${escapeHtml(c)}</span>`).join(' ')}</div>` : ''}
        <div class="codebox">${escapeHtml(JSON.stringify(ext, null, 2))}</div>
        <div style="margin-top:10px;display:flex;gap:8px">
          <button class="btn success sm" data-review-intake="${res.id}">Validate &amp; Approve</button>
        </div>
      </div>`;
    loadIntake();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function uploadDocumentOcr() {
  const file = $('#docFile').files[0];
  if (!file) {
    showToast('Select a PO / schedule text or CSV document first.', 'warn');
    return;
  }
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await api(`/api/import/document?default_plant=${encodeURIComponent(state.plant)}`, {
      method: 'POST',
      body: fd,
    });
    showToast(`Extracted ${res.extracted_count} candidate record(s) from ${res.filename} for human validation.`, 'success');
    $('#docFile').value = '';
    loadIntake();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function loadIntake() {
  try {
    const rows = await api('/api/ai/intake');
    const pending = rows.filter((r) => r.status === 'Pending Review');
    updateNavBadges(Number($('#badgeExceptions')?.textContent || 0), pending.length);

    $('#intakeQueue').innerHTML = pending.length
      ? pending.map((r) => `
          <div class="alert-item AMBER">
            <div>
              <strong>#${r.id} · ${escapeHtml(r.extracted.name || r.extracted.project || r.extracted.customer)}</strong>
              — ${fmtNum(r.extracted.quantity)} m³ · ${escapeHtml(r.extracted.product)} · ${escapeHtml(r.extracted.plant)} · due ${r.extracted.required_date}
              ${r.duplicate_warning ? `<span class="pill RED">${escapeHtml(r.duplicate_warning)}</span>` : ''}
              <div class="alert-meta">"${escapeHtml(r.raw_text.slice(0, 120))}" · Source: ${escapeHtml(r.source_type)} · Confidence ${Math.round(r.confidence * 100)}%</div>
            </div>
            <div class="alert-right">
              <button class="btn sm" data-review-intake="${r.id}">Review</button>
            </div>
          </div>`).join('')
      : '<div class="muted small">No pending AI extractions. Every extracted record requires human validation before entering the Demand Register.</div>';
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function openIntakeReviewModal(intakeId) {
  const rows = await api('/api/ai/intake');
  const item = rows.find((x) => x.id === intakeId);
  if (!item) return;
  state.reviewIntakeId = intakeId;
  const e = item.extracted;
  $('#rv_type').value = e.demand_type || 'Internal';
  $('#rv_name').value = e.project || e.customer || e.name || '';
  $('#rv_plant').value = e.plant || state.plant;
  $('#rv_product').value = e.product || state.product;
  $('#rv_qty').value = e.quantity || 0;
  $('#rv_date').value = e.required_date || state.meta.today;
  $('#rv_conf').value = e.confidence || 'Probable';
  $('#rv_margin').value = e.margin_per_unit || 90;
  $('#rv_pdays').value = e.programme_days || 0;
  $('#rv_pcost').value = e.programme_cost_per_day || 0;
  $('#rvRawText').textContent = `Raw source (${item.source_type}): "${item.raw_text}"`;
  openModal('aiReviewModal');
}

async function submitIntakeReview(action) {
  const dtype = $('#rv_type').value;
  const nameVal = $('#rv_name').value.trim();
  const edits = {
    demand_type: dtype,
    project: dtype === 'Internal' ? nameVal : '',
    customer: dtype === 'External' ? nameVal : '',
    name: nameVal,
    plant: $('#rv_plant').value,
    product: $('#rv_product').value,
    quantity: Number($('#rv_qty').value || 0),
    required_date: $('#rv_date').value,
    confidence: $('#rv_conf').value,
    margin_per_unit: Number($('#rv_margin').value || 0),
    programme_days: Number($('#rv_pdays').value || 0),
    programme_cost_per_day: Number($('#rv_pcost').value || 0),
  };
  try {
    const res = await api(`/api/ai/intake/${state.reviewIntakeId}/review`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        user: authStore.user?.username || 'demo-scheduler',
        edits,
      }),
    });
    closeModal('aiReviewModal');
    showToast(
      res.status === 'Approved'
        ? `Validated & added to Demand Register as ${res.demand_id}.`
        : `Extraction #${state.reviewIntakeId} rejected.`,
      res.status === 'Approved' ? 'success' : 'info'
    );
    loadIntake();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- 9. Audit Trail & Override Analytics ---------------- */

async function loadAudit() {
  try {
    const [rows, analytics] = await Promise.all([
      api(`/api/audit?plant=${encodeURIComponent(state.plant)}`),
      api(`/api/audit/analytics?plant=${encodeURIComponent(state.plant)}`),
    ]);

    $('#auditAnalytics').innerHTML = [
      { label: 'Model Adoption Rate', val: `${analytics.model_adoption_pct}%`, sub: `Target >${analytics.adoption_target_pct}% (Proposal Sec 18)`, cls: analytics.meets_adoption_target ? 'good' : 'warn' },
      { label: 'Recorded Decisions', val: String(analytics.total_decisions), sub: `${analytics.accept_count} Accepted · ${analytics.override_count} Overridden` },
      { label: 'Net Override Delta', val: fmtSignedRM(analytics.net_override_delta_rm), sub: 'Cumulative economic impact', cls: analytics.net_override_delta_rm >= 0 ? 'good' : 'bad' },
      { label: 'Rule 6 Reviews', val: `${analytics.pending_rule6_reviews} pending`, sub: `${analytics.resolved_rule6_reviews} resolved`, cls: analytics.pending_rule6_reviews > 0 ? 'bad' : 'good' },
    ].map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value ${k.cls || ''}">${k.val}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>`).join('');

    $('#overrideReasonsBox').innerHTML = analytics.top_override_reasons.length
      ? analytics.top_override_reasons.map((r) => `<span class="pill prob">${escapeHtml(r.reason)}: ${r.count}</span>`).join(' ')
      : '<span class="muted small">No overrides recorded yet. Override reasons build the learning dataset ("What does the algorithm get wrong?").</span>';

    $('#auditTableBody').innerHTML = rows.length
      ? rows.map((a) => `
          <tr>
            <td class="mono small">${a.timestamp.replace('T', ' ').slice(0, 19)}</td>
            <td><span class="pill ${a.action_type === 'Accept' ? 'GREEN' : (a.action_type === 'Override' ? 'AMBER' : 'Internal')}">${a.action_type}</span></td>
            <td class="mono">${escapeHtml(a.demand_id)}<div class="small muted">${escapeHtml(a.product || '')}</div></td>
            <td class="num">${fmtNum(a.recommended)} m³</td>
            <td class="num"><strong>${fmtNum(a.actual)} m³</strong></td>
            <td class="num ${a.delta_value >= 0 ? 'good' : 'bad'}">${fmtSignedRM(a.delta_value)}</td>
            <td class="small">${escapeHtml(a.reason)}${a.review_notes ? `<div class="muted">Review: ${escapeHtml(a.review_notes)}</div>` : ''}</td>
            <td class="small">${escapeHtml(a.user)}<div class="muted">${escapeHtml(a.user_role || '')}</div></td>
            <td>
              ${a.review_flag
                ? (a.review_status === 'Pending'
                    ? `<button class="btn danger xs" data-resolve-audit="${a.id}">Review Pending</button>`
                    : `<span class="pill ${a.review_status}">${a.review_status}</span>`)
                : '<span class="muted">—</span>'}
            </td>
          </tr>`).join('')
      : '<tr><td colspan="9" class="muted" style="text-align:center;padding:20px">No decisions recorded yet. Accept or override recommendations in the Allocation Workbench.</td></tr>';
  } catch (err) {
    showToast(`Audit error: ${err.message}`, 'error');
  }
}

/* ---------------- 10. Pilot Business Outcomes & KPIs ---------------- */

async function loadKpis() {
  try {
    const data = await api('/api/kpis');
    const ev = data.economic_value;
    const lm = data.live_decision_metrics;

    $('#kpiSummaryCards').innerHTML = [
      { label: 'Annualised Pilot Value', val: fmtRM(ev.total_annual_rm), sub: `Proposal conservative benchmark: ${fmtRM(ev.proposal_conservative_benchmark_rm)}/yr`, cls: 'good' },
      { label: 'Inventory Carrying Benefit', val: fmtRM(ev.inventory_annual_rm), sub: '12% carrying cost × excess reduction' },
      { label: 'Captured Margin Benefit', val: fmtRM(ev.margin_annual_rm), sub: 'Annualised avoided lost external margin' },
      { label: 'Avoided Delay Exposure', val: fmtRM(ev.programme_annual_rm), sub: 'Annualised saved programme days' },
      { label: 'Live Model Adoption', val: `${lm.model_adoption_pct}%`, sub: `Target >${lm.adoption_target_pct}% · ${lm.total_decisions_recorded} decisions`, cls: lm.model_adoption_pct >= 80 ? 'good' : 'warn' },
    ].map((k) => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value ${k.cls || ''}">${k.val}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>`).join('');

    $('#kpiTableBody').innerHTML = data.kpis.map((k) => `
      <tr>
        <td><strong>${escapeHtml(k.name)}</strong><div class="small muted">${escapeHtml(k.target_desc)}</div></td>
        <td><input type="number" class="inline-num" value="${k.before_val}" data-kpi-id="${k.id}" data-kpi-field="before_val"> <span class="small muted">${escapeHtml(k.unit)}</span></td>
        <td><input type="number" class="inline-num" value="${k.pilot_val}" data-kpi-id="${k.id}" data-kpi-field="pilot_val"> <span class="small muted">${escapeHtml(k.unit)}</span></td>
        <td class="num"><strong class="${k.improved ? 'good' : 'bad'}">${k.change_pct >= 0 ? '+' : ''}${k.change_pct}%</strong></td>
      </tr>`).join('');

    $$('[data-kpi-id]').forEach((inp) => {
      inp.addEventListener('change', async () => {
        try {
          await api(`/api/kpis/${inp.dataset.kpiId}`, {
            method: 'PUT',
            body: JSON.stringify({ [inp.dataset.kpiField]: Number(inp.value) }),
          });
          showToast('KPI baseline/pilot updated.', 'success');
          loadKpis();
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    });
  } catch (err) {
    showToast(`KPI load error: ${err.message}`, 'error');
  }
}

/* ---------------- 11. Settings — Rules & Inline Capacity Editor ---------------- */

async function loadSettings() {
  try {
    const [rules, caps] = await Promise.all([
      api('/api/rules'),
      api(`/api/capacity?plant=${encodeURIComponent(state.plant)}&product=${encodeURIComponent(state.product)}`),
    ]);

    $('#rulesTableBody').innerHTML = rules.map((r) => `
      <tr>
        <td class="mono small">${escapeHtml(r.key)}<div class="muted">${escapeHtml(r.category)}</div></td>
        <td><input type="number" step="0.01" class="inline-num" value="${r.value}" data-rule-key="${escapeHtml(r.key)}"> <span class="small muted">${escapeHtml(r.unit)}</span></td>
        <td class="small muted">${escapeHtml(r.description)}</td>
      </tr>`).join('');

    $$('[data-rule-key]').forEach((inp) => {
      inp.addEventListener('change', async () => {
        try {
          await api(`/api/rules/${encodeURIComponent(inp.dataset.ruleKey)}`, {
            method: 'PUT',
            body: JSON.stringify({ value: Number(inp.value) }),
          });
          showToast(`Updated rule ${inp.dataset.ruleKey} = ${inp.value}.`, 'success');
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    });

    $('#capTableBody').innerHTML = caps.map((b) => `
      <tr>
        <td class="mono small">${b.production_date}</td>
        <td><input type="number" class="inline-num" value="${b.theoretical}" data-cap-date="${b.production_date}" data-cap-field="theoretical"></td>
        <td><input type="number" class="inline-num" value="${b.maintenance}" data-cap-date="${b.production_date}" data-cap-field="maintenance"></td>
        <td><input type="number" class="inline-num" value="${b.downtime}" data-cap-date="${b.production_date}" data-cap-field="downtime"></td>
        <td><input type="number" class="inline-num" value="${b.changeover}" data-cap-date="${b.production_date}" data-cap-field="changeover"></td>
        <td><input type="number" class="inline-num" value="${b.stock_on_hand}" data-cap-date="${b.production_date}" data-cap-field="stock_on_hand"></td>
        <td class="num"><strong>${fmtNum(b.available)} m³</strong></td>
      </tr>`).join('');

    $$('[data-cap-date]').forEach((inp) => {
      inp.addEventListener('change', async () => {
        try {
          await api(
            `/api/capacity/${encodeURIComponent(state.plant)}/${encodeURIComponent(state.product)}/${inp.dataset.capDate}`,
            { method: 'PUT', body: JSON.stringify({ [inp.dataset.capField]: Number(inp.value) }) }
          );
          showToast(`Updated ${inp.dataset.capField} for ${inp.dataset.capDate}.`, 'success');
          loadSettings();
        } catch (err) {
          showToast(err.message, 'error');
        }
      });
    });
  } catch (err) {
    showToast(`Settings error: ${err.message}`, 'error');
  }
}

async function resetDemoData() {
  try {
    await api('/api/reset', { method: 'POST' });
    closeModal('confirmResetModal');
    showToast('Full seed dataset restored (demands, capacities, rules, KPIs, history).', 'success');
    state.selWeekIdx = null;
    state.bucketDate = null;
    refreshActiveView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- Excel / CSV Import Modal ---------------- */

function openImportModal() {
  $('#importFile').value = '';
  $('#importSummary').textContent = '';
  $('#importPreview').innerHTML = '';
  $('#commitImportBtn').disabled = true;
  state.importRows = [];
  openModal('importModal');
}

async function previewImportFile() {
  const f = $('#importFile').files[0];
  if (!f) {
    showToast('Choose a .csv or .xlsx file first.', 'warn');
    return;
  }
  const fd = new FormData();
  fd.append('file', f);
  try {
    const d = await api('/api/import/preview', { method: 'POST', body: fd });
    state.importRows = d.rows;
    const missHtml = d.missing_required_columns?.length
      ? ` · <b class="bad">Missing required columns: ${escapeHtml(d.missing_required_columns.join(', '))}</b>`
      : '';
    $('#importSummary').innerHTML = `${d.total} rows · <b class="good">${d.valid} valid</b> · <b class="bad">${d.invalid} invalid</b>${missHtml}`;
    $('#importPreview').innerHTML = `
      <table>
        <thead><tr><th>Row</th><th>ID</th><th>Type</th><th>Name</th><th>Plant / Product</th><th>Qty</th><th>Required / Latest</th><th>Margin</th><th>Conf.</th><th>Validation</th></tr></thead>
        <tbody>
          ${d.rows.map((r) => `
            <tr style="${r.valid ? '' : 'background:var(--red-soft)'}">
              <td class="num">${r.row}</td>
              <td class="mono small">${escapeHtml(r.source_ref || 'auto')}</td>
              <td>${escapeHtml(r.demand_type)}</td>
              <td>${escapeHtml(r.project_name || r.customer_name)}</td>
              <td class="small">${escapeHtml(r.plant)} · ${escapeHtml(r.product)}</td>
              <td class="num">${fmtNum(r.quantity)}</td>
              <td class="mono small">${escapeHtml(r.required_date)}${r.latest_date ? `<br>→ ${escapeHtml(r.latest_date)}` : ''}</td>
              <td class="num">${fmtRM(r.margin_per_unit)}</td>
              <td>${escapeHtml(r.confidence)}</td>
              <td class="small">${r.valid ? '<span class="good"><b>OK</b></span>' : `<span class="bad">${escapeHtml(r.errors.join('; '))}</span>`}</td>
            </tr>`).join('')}
        </tbody>
      </table>`;
    $('#commitImportBtn').disabled = d.valid === 0;
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function commitImport() {
  try {
    const res = await api('/api/import/commit', {
      method: 'POST',
      body: JSON.stringify({ rows: state.importRows }),
    });
    closeModal('importModal');
    showToast(`Imported ${res.imported} valid demand record(s).`, 'success');
    loadDemands();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ---------------- Event Wiring ---------------- */

function bindEvents() {
  $$('#navBar button').forEach((b) => b.addEventListener('click', () => showView(b.dataset.view)));

  $('#plantSel').addEventListener('change', (e) => {
    state.plant = e.target.value;
    state.selWeekIdx = null;
    state.bucketDate = null;
    syncProductSelector();
    refreshActiveView();
  });

  $('#productSel').addEventListener('change', (e) => {
    state.product = e.target.value;
    state.selWeekIdx = null;
    state.bucketDate = null;
    refreshActiveView();
  });

  $('#roleSel').addEventListener('change', (e) => switchRole(e.target.value));

  // Global delegated click handlers for dynamic action buttons
  document.addEventListener('click', (e) => {
    const jump = e.target.closest('[data-jump-view]');
    if (jump) {
      if (jump.dataset.jumpProd) {
        state.product = jump.dataset.jumpProd;
        syncProductSelector();
      }
      if (jump.dataset.jumpWeek) state.bucketDate = jump.dataset.jumpWeek;
      showView(jump.dataset.jumpView);
      return;
    }
    const editBtn = e.target.closest('[data-edit-demand]');
    if (editBtn) { openDemandModal(editBtn.dataset.editDemand); return; }
    const delBtn = e.target.closest('[data-del-demand]');
    if (delBtn) { deleteDemand(delBtn.dataset.delDemand); return; }
    const whyBtn = e.target.closest('[data-why-id]');
    if (whyBtn) { openExplainDrawer(whyBtn.dataset.whyId); return; }
    const ovBtn = e.target.closest('[data-override-id]');
    if (ovBtn) { openOverrideModal(ovBtn.dataset.overrideId); return; }
    const revIntake = e.target.closest('[data-review-intake]');
    if (revIntake) { openIntakeReviewModal(Number(revIntake.dataset.reviewIntake)); return; }
    const revAudit = e.target.closest('[data-resolve-audit]');
    if (revAudit) { openRule6ReviewModal(Number(revAudit.dataset.resolveAudit)); return; }
    const closeBtn = e.target.closest('[data-close-modal]');
    if (closeBtn) { closeModal(closeBtn.dataset.closeModal); return; }
  });

  // Close drawer on backdrop click
  $('#drawerBackdrop').addEventListener('click', (e) => {
    if (e.target.id === 'drawerBackdrop') $('#drawerBackdrop').classList.remove('open');
  });

  // Escape closes modals & drawers
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      $$('.modal.open').forEach((m) => m.classList.remove('open'));
      $('#drawerBackdrop')?.classList.remove('open');
    }
  });

  // Demand Register controls
  $('#btnAddDemand').addEventListener('click', () => openDemandModal(null));
  $('#btnOpenImport').addEventListener('click', openImportModal);
  $('#btnExportDemands').addEventListener('click', () => {
    window.location.href = `/api/demands/export.csv?plant=${encodeURIComponent(state.plant)}`;
  });
  $('#btnSaveDemand').addEventListener('click', saveDemand);
  ['fltProduct', 'fltType', 'fltConf', 'fltStatus'].forEach((id) => $(`#${id}`).addEventListener('change', loadDemands));
  $('#fltText').addEventListener('input', loadDemands);

  // Workbench controls
  $('#bucketSel').addEventListener('change', () => { state.bucketDate = $('#bucketSel').value; runAllocation(); });
  $('#progModeSel').addEventListener('change', runAllocation);
  $('#btnRunAlloc').addEventListener('click', runAllocation);
  $('#btnApproveAll').addEventListener('click', approveFullRecommendation);
  $('#ovActual').addEventListener('input', updateOverridePreview);
  $('#ovReasonSel').addEventListener('change', (e) => { if (e.target.value) $('#ovReason').value = e.target.value; });
  $('#btnSubmitOverride').addEventListener('click', submitOverride);

  // Scenario controls
  $('#btnRunScenario').addEventListener('click', runCustomScenario);

  // Exception & Rule 6 controls
  $('#fltExcLevel').addEventListener('change', loadExceptions);
  $('#btnRefreshExc').addEventListener('click', loadExceptions);
  $('#btnSubmitR6').addEventListener('click', submitRule6Resolution);

  // AI & Document controls
  $('#btnExtractAi').addEventListener('click', extractAiText);
  $('#btnUploadDoc').addEventListener('click', uploadDocumentOcr);
  $('#btnApproveAi').addEventListener('click', () => submitIntakeReview('edit'));
  $('#btnRejectAi').addEventListener('click', () => submitIntakeReview('reject'));

  // Import modal controls
  $('#btnPreviewImport').addEventListener('click', previewImportFile);
  $('#commitImportBtn').addEventListener('click', commitImport);

  // Audit controls
  $('#btnExportAudit').addEventListener('click', () => {
    window.location.href = `/api/audit/export.csv?plant=${encodeURIComponent(state.plant)}`;
  });
  $('#btnRefreshAudit').addEventListener('click', loadAudit);

  // Settings controls
  $('#btnOpenReset').addEventListener('click', () => openModal('confirmResetModal'));
  $('#btnConfirmReset').addEventListener('click', resetDemoData);
}

bindEvents();
boot();
