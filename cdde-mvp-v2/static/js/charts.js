/* Zero-dependency offline SVG data visualisations for CDDE MVP v2.0.
 * - Capacity Waterfall (Proposal Sec 27)
 * - 12-Week Rolling Demand vs Capacity Stacked Bar + Line Chart (Proposal Sec 36)
 * - Scenario Comparison Side-by-Side Value Chart (Proposal Sec 38)
 * - 12-Week Demand Forecast with 80% / 95% Confidence Bands (Proposal Sec 44)
 */

import { escapeHtml, fmtNum, fmtRM } from './api.js';

export function renderCapacityWaterfall(breakdown) {
  if (!breakdown) return '';
  const items = [
    { label: 'Theoretical', val: breakdown.theoretical, color: '#2b5f9e' },
    { label: '− Maint.', val: -breakdown.maintenance, color: '#c45b5b' },
    { label: '− Downtime', val: -breakdown.downtime, color: '#d48244' },
    { label: '− Changeover', val: -breakdown.changeover, color: '#c89b3c' },
    { label: '− Committed', val: -breakdown.committed, color: '#7a8a9c' },
    { label: '+ Stock', val: breakdown.stock_on_hand || 0, color: '#1b8a5a' },
    { label: 'Available', val: breakdown.available, color: '#1455d9', final: true },
  ];
  const maxVal = Math.max(breakdown.theoretical + (breakdown.stock_on_hand || 0), breakdown.available, 1);
  const w = 680, h = 156, padL = 16, padR = 16, padT = 24, padB = 34;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const colW = plotW / items.length;
  const barW = Math.min(54, colW * 0.56);

  let running = 0;
  const bars = items.map((it, idx) => {
    const cx = padL + idx * colW + (colW - barW) / 2;
    let yTop, barH;
    if (idx === 0 || it.final) {
      barH = Math.max(2, (Math.max(0, it.val) / maxVal) * plotH);
      yTop = padT + plotH - barH;
      if (idx === 0) running = it.val;
    } else if (it.val < 0) {
      const start = running;
      running = Math.max(0, running + it.val);
      const y1 = padT + plotH - (start / maxVal) * plotH;
      const y2 = padT + plotH - (running / maxVal) * plotH;
      yTop = y1;
      barH = Math.max(2, y2 - y1);
    } else {
      const start = running;
      running += it.val;
      const y1 = padT + plotH - (running / maxVal) * plotH;
      const y2 = padT + plotH - (start / maxVal) * plotH;
      yTop = y1;
      barH = Math.max(2, y2 - y1);
    }
    const valStr = it.final || idx === 0
      ? `${fmtNum(it.val)}`
      : (it.val === 0 ? '0' : `${it.val > 0 ? '+' : ''}${fmtNum(it.val)}`);
    return `
      <g>
        <rect x="${cx.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="4" fill="${it.color}" opacity="${it.val === 0 && !it.final ? 0.25 : 0.92}"/>
        <text x="${(cx + barW / 2).toFixed(1)}" y="${Math.max(13, yTop - 6).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="650" fill="#1b2b3d">${escapeHtml(valStr)}</text>
        <text x="${(cx + barW / 2).toFixed(1)}" y="${h - 12}" text-anchor="middle" font-size="11" fill="#5b6a7a">${escapeHtml(it.label)}</text>
      </g>`;
  }).join('');

  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Capacity waterfall breakdown">
    <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="#d6dee6" stroke-width="1"/>
    ${bars}
  </svg>`;
}

export function renderRolling12WeekChart(weeks, selectedIdx = null) {
  if (!weeks || !weeks.length) return '<div class="muted small">No capacity buckets available.</div>';
  const w = 960, h = 230, padL = 52, padR = 20, padT = 20, padB = 42;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxY = Math.max(
    ...weeks.map((wk) => Math.max(wk.available, wk.planning)),
    100
  ) * 1.12;

  const colW = plotW / weeks.length;
  const barW = Math.min(36, colW * 0.54);
  const yOf = (v) => padT + plotH - (v / maxY) * plotH;

  // Horizontal grid lines
  const gridTicks = [0, 0.25, 0.5, 0.75, 1.0].map((f) => {
    const val = maxY * f;
    const y = yOf(val);
    return `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#e7edf3" stroke-width="1"/>
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6d7c8c">${fmtNum(val)}</text>`;
  }).join('');

  const capPoints = [];
  const bars = weeks.map((wk, idx) => {
    const cx = padL + idx * colW + (colW - barW) / 2;
    const midX = cx + barW / 2;
    capPoints.push(`${midX.toFixed(1)},${yOf(wk.available).toFixed(1)}`);

    const hFirm = (wk.firm / maxY) * plotH;
    const hProb = (wk.probable / maxY) * plotH;
    const hFore = (wk.forecast / maxY) * plotH;
    const yFirm = padT + plotH - hFirm;
    const yProb = yFirm - hProb;
    const yFore = yProb - hFore;
    const isSel = selectedIdx === idx;

    const riskColor = wk.risk === 'RED' ? '#c22d2d' : (wk.risk === 'AMBER' ? '#c97e00' : '#117a4b');
    return `
      <g class="svg-week-col" data-week-idx="${idx}" style="cursor:pointer">
        ${isSel ? `<rect x="${(cx - 5).toFixed(1)}" y="${padT}" width="${(barW + 10).toFixed(1)}" height="${plotH}" rx="5" fill="#1455d9" opacity="0.08"/>` : ''}
        <rect x="${cx.toFixed(1)}" y="${yFirm.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, hFirm).toFixed(1)}" fill="#1b56c4"/>
        <rect x="${cx.toFixed(1)}" y="${yProb.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, hProb).toFixed(1)}" fill="#6ea0e6"/>
        <rect x="${cx.toFixed(1)}" y="${yFore.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, hFore).toFixed(1)}" fill="#c5d4e6"/>
        <circle cx="${midX.toFixed(1)}" cy="${h - 26}" r="4.5" fill="${riskColor}"/>
        <text x="${midX.toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="10.5" font-weight="${isSel ? '700' : '500'}" fill="#344658">W${idx + 1}</text>
      </g>`;
  }).join('');

  const capLine = `<polyline fill="none" stroke="#0f2942" stroke-width="2.2" stroke-dasharray="6,4" points="${capPoints.join(' ')}"/>`;
  const capDots = weeks.map((wk, idx) => {
    const midX = padL + idx * colW + colW / 2;
    return `<circle cx="${midX.toFixed(1)}" cy="${yOf(wk.available).toFixed(1)}" r="3.2" fill="#0f2942"/>`;
  }).join('');

  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="12-Week Demand versus Capacity">
    ${gridTicks}
    ${bars}
    ${capLine}
    ${capDots}
  </svg>`;
}

export function renderScenarioComparisonChart(scenarios) {
  if (!scenarios || !scenarios.length) return '';
  const w = 680, h = 210, padL = 62, padR = 20, padT = 22, padB = 42;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxVal = Math.max(...scenarios.map((s) => s.total_value), 1) * 1.16;
  const colW = plotW / scenarios.length;
  const barW = Math.min(72, colW * 0.45);
  const yOf = (v) => padT + plotH - (v / maxVal) * plotH;

  const grid = [0, 0.5, 1].map((f) => {
    const val = maxVal * f;
    const y = yOf(val);
    return `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#e7edf3"/>
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6d7c8c">${fmtNum(val / 1000)}k</text>`;
  }).join('');

  const cols = scenarios.map((s, idx) => {
    const cx = padL + idx * colW + (colW - barW) / 2;
    const hC = (Math.max(0, s.contribution) / maxVal) * plotH;
    const hP = (Math.max(0, s.programme) / maxVal) * plotH;
    const yC = padT + plotH - hC;
    const yP = yC - hP;
    const shortName = s.name.length > 22 ? s.name.slice(0, 21) + '…' : s.name;
    return `
      <g>
        <rect x="${cx.toFixed(1)}" y="${yC.toFixed(1)}" width="${barW.toFixed(1)}" height="${hC.toFixed(1)}" fill="#1b56c4"/>
        <rect x="${cx.toFixed(1)}" y="${yP.toFixed(1)}" width="${barW.toFixed(1)}" height="${hP.toFixed(1)}" fill="#117a4b"/>
        <text x="${(cx + barW / 2).toFixed(1)}" y="${Math.max(13, yP - 6).toFixed(1)}" text-anchor="middle" font-size="11.5" font-weight="700" fill="#162436">${escapeHtml(fmtRM(s.total_value))}</text>
        <text x="${(cx + barW / 2).toFixed(1)}" y="${h - 14}" text-anchor="middle" font-size="11" fill="#415264">${escapeHtml(shortName)}</text>
      </g>`;
  }).join('');

  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Scenario economic value comparison">
    ${grid}
    ${cols}
  </svg>`;
}

export function renderForecastChart(projections) {
  if (!projections || !projections.length) return '';
  const w = 960, h = 250, padL = 54, padR = 20, padT = 22, padB = 38;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxY = Math.max(
    ...projections.map((p) => Math.max(p.ci95_high, p.available_capacity, p.registered_planning)),
    100
  ) * 1.12;

  const stepX = projections.length > 1 ? plotW / (projections.length - 1) : plotW;
  const xOf = (i) => padL + i * stepX;
  const yOf = (v) => padT + plotH - (v / maxY) * plotH;

  const grid = [0, 0.25, 0.5, 0.75, 1].map((f) => {
    const val = maxY * f;
    const y = yOf(val);
    return `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#e7edf3"/>
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#6d7c8c">${fmtNum(val)}</text>`;
  }).join('');

  const poly = (hiKey, loKey) => {
    const top = projections.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p[hiKey]).toFixed(1)}`);
    const bot = [...projections].reverse().map((p, ri) => {
      const i = projections.length - 1 - ri;
      return `${xOf(i).toFixed(1)},${yOf(p[loKey]).toFixed(1)}`;
    });
    return top.concat(bot).join(' ');
  };

  const fcLine = projections.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.forecast).toFixed(1)}`).join(' ');
  const capLine = projections.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.available_capacity).toFixed(1)}`).join(' ');
  const regLine = projections.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.registered_planning).toFixed(1)}`).join(' ');

  const markers = projections.map((p, i) => `
    <circle cx="${xOf(i).toFixed(1)}" cy="${yOf(p.forecast).toFixed(1)}" r="${p.is_spike ? 5 : 3.5}" fill="${p.is_spike ? '#c22d2d' : '#1b56c4'}"/>
    <text x="${xOf(i).toFixed(1)}" y="${h - 12}" text-anchor="middle" font-size="10.5" fill="#465668">W${p.week_index}</text>
  `).join('');

  return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="12-Week Baseline Forecast with Confidence Intervals">
    ${grid}
    <polygon points="${poly('ci95_high', 'ci95_low')}" fill="#1b56c4" opacity="0.10"/>
    <polygon points="${poly('ci80_high', 'ci80_low')}" fill="#1b56c4" opacity="0.18"/>
    <polyline fill="none" stroke="#0f2942" stroke-width="2" stroke-dasharray="6,4" points="${capLine}"/>
    <polyline fill="none" stroke="#117a4b" stroke-width="1.8" points="${regLine}"/>
    <polyline fill="none" stroke="#1b56c4" stroke-width="2.6" points="${fcLine}"/>
    ${markers}
  </svg>`;
}
