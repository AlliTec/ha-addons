// Farm Assistant > Tools (2026-12-21). The first tool is the incubator. Add later tools as another <div class="tool-panel"> and a TOOLS entry.
(function () {
    const API = (p) => 'api/' + p;      // relative: works behind HA ingress
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    let guide = null;
    const folded = {};                  // {batch id or 'compare': open?} as the user left it, so saving a number does not fold or unfold anything
    let saved = '';                     // the box saved last, so the page can say so next to its Save button
    let picked = null;                  // the batches being compared, one per colour; null until the page first loads

    const TOOLS = { incubator: { label: 'Incubator', icon: 'fa-egg', render: renderIncubator } };

    async function j(url, opts) {
        const r = await fetch(API(url), opts);
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
        return r.json();
    }
    const send = (method, url, body) => j(url, { method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });

    function nowLocal() { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); }

    async function renderIncubator(box) {
        guide = guide || await j('incubation/guide');
        const { batches, average, progress_average: progressAvg } = await j('incubation');
        const width = Math.max(300, Math.min(640, box.clientWidth - 40));
        const open = batches.filter((b) => !b.closed), shut = batches.filter((b) => b.closed);
        box.innerHTML = `
            <div class="inc-bar"><button id="inc-new" class="action-btn add-btn"><i class="fa-solid fa-plus"></i> New batch</button></div>
            <form id="inc-form" class="inc-form" style="display:none">
                <label>Egg type <select id="inc-type">${Object.entries(guide.species).map(([k, v]) => `<option value="${esc(k)}">${esc(v.label)} (${v.days} days)</option>`).join('')}</select></label>
                <label>Number of eggs <input id="inc-count" type="number" min="1" required></label>
                <label>Eggs put in at <input id="inc-when" type="datetime-local" value="${nowLocal()}" required></label>
                <label>Incubator <input id="inc-name" type="text" placeholder="optional"></label>
                <label>Notes <input id="inc-notes" type="text" placeholder="optional (breed, where the eggs came from)"></label>
                <button type="submit" class="action-btn add-btn">Start batch</button>
                <button type="button" id="inc-cancel" class="action-btn">Cancel</button>
                <div id="inc-preview" class="inc-note"></div>
            </form>
            ${open.length ? open.map((b) => card(b, progressAvg, width)).join('') : '<p class="inc-note">No batches in the incubator.</p>'}
            <div id="inc-compare"></div>
            ${shut.length ? `<h4>Finished batches (${shut.length})</h4>` + shut.map((b, i) => finishedCard(b, average, progressAvg, width, i === 0)).join('') : ''}
            <details class="inc-guide"><summary>Settings and tips (from extension-service tables)</summary>
                <table class="inc-table"><tr><th></th><th>Days</th><th>Temp (forced air)</th><th>Humidity</th><th>Lockdown humidity</th><th>Stop turning</th><th>Candle on days</th></tr>
                ${Object.values(guide.species).map((s) => `<tr><td>${esc(s.label)}</td><td>${s.range[0] === s.range[1] ? s.days : s.range.join('-')}</td><td>${s.temp_c} C / ${s.temp_f} F</td><td>${esc(s.humidity)}</td><td>${esc(s.lockdown_humidity)}</td><td>day ${s.stop_turning}</td><td>${s.candle.join(', ')}</td></tr>`).join('')}</table>
                <ul>${guide.tips.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>
                <p class="inc-note">${Object.values(guide.species).map((s) => esc(s.label) + ': ' + esc(s.sources)).join('<br>')}<br>Follow your incubator's own manual first; it knows its own sensors.</p>
            </details>`;
        renderCompare(box.querySelector('#inc-compare'), batches, average, width);
        box.querySelectorAll('[data-fold]').forEach((el) => el.ontoggle = () => { folded[el.dataset.fold] = el.open; });
        const form = box.querySelector('#inc-form');
        box.querySelector('#inc-new').onclick = () => { form.style.display = 'grid'; preview(); };
        box.querySelector('#inc-cancel').onclick = () => { form.style.display = 'none'; };
        const preview = () => {
            const t = box.querySelector('#inc-type').value, w = box.querySelector('#inc-when').value;
            if (!w) return;
            const d = new Date(w); d.setDate(d.getDate() + guide.species[t].days);
            box.querySelector('#inc-preview').textContent = 'Expected hatch: ' + d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
        };
        box.querySelector('#inc-type').onchange = preview; box.querySelector('#inc-when').onchange = preview;
        form.onsubmit = async (e) => {
            e.preventDefault();
            try {
                await send('POST', 'incubation', { egg_type: box.querySelector('#inc-type').value, eggs_set: +box.querySelector('#inc-count').value, set_at: box.querySelector('#inc-when').value,
                    incubator: box.querySelector('#inc-name').value || null, notes: box.querySelector('#inc-notes').value || null });
                renderIncubator(box);
            } catch (err) { alert('Could not save the batch: ' + err.message); }
        };
        box.querySelectorAll('[data-tick]').forEach((el) => el.onchange = async () => {
            const [id, key] = el.dataset.tick.split('|');
            try { await send('PUT', `incubation/${id}/task/${key}`, { done: el.checked }); renderIncubator(box); } catch (err) { alert(err.message); el.checked = !el.checked; }
        });
        box.querySelectorAll('[data-finish]').forEach((el) => el.onclick = async () => {
            if (!confirm(`Finish this batch with ${el.dataset.total} hatched in total? Its record is then kept and cannot be changed.`)) return;
            try { await send('PUT', `incubation/${el.dataset.finish}/finish`); renderIncubator(box); } catch (err) { alert(err.message); }
        });
        box.querySelectorAll('[data-count]').forEach((el) => el.onchange = async () => {
            if (el.value === '') { el.value = el.defaultValue; return; }
            try { await send('PUT', `incubation/${el.dataset.count}`, { count: +el.value }); saved = el.dataset.count; renderIncubator(box); } catch (err) { alert('Not saved: ' + err.message); el.value = el.defaultValue; }
        });
        // Leaving a box saves it, and pressing Save leaves the box: the button only has to answer when there was nothing new.
        box.querySelectorAll('[data-save]').forEach((el) => el.onclick = () => {
            const boxes = [...box.querySelectorAll('[data-count]')].filter((c) => c.dataset.count.startsWith(el.dataset.save));
            if (boxes.every((c) => c.value === c.defaultValue)) el.nextElementSibling.textContent = boxes.some((c) => c.value !== '') ? 'Saved' : 'Type a number first';
        });
        box.querySelectorAll('[data-edit-form]').forEach((f) => {
            box.querySelector(`[data-edit="${f.dataset.editForm}"]`).onclick = () => { f.style.display = 'grid'; };
            f.querySelector('[data-edit-cancel]').onclick = () => { f.reset(); f.style.display = 'none'; };
            f.onsubmit = async (e) => {
                e.preventDefault();
                try { await send('PUT', 'incubation/' + f.dataset.editForm, { eggs_set: +f.elements.eggs.value, set_at: f.elements.when.value }); renderIncubator(box); } catch (err) { alert('Not saved: ' + err.message); }
            };
        });
        box.querySelectorAll('[data-del]').forEach((el) => el.onclick = async () => {
            if (!confirm('Delete this batch and its record?')) return;
            try { await send('DELETE', 'incubation/' + el.dataset.del); renderIncubator(box); } catch (err) { alert(err.message); }
        });
    }

    const typeLabel = (b) => esc(guide.species[b.egg_type] ? guide.species[b.egg_type].label : b.egg_type);
    const dayText = (iso, opts) => new Date(iso + 'T12:00').toLocaleDateString(undefined, opts || { weekday: 'short', day: 'numeric', month: 'short' });
    const countBox = (url, value, max, label) => `<input class="inc-count" type="number" min="0" ${max ? `max="${max}"` : ''} step="1" inputmode="numeric" data-count="${url}" value="${value == null ? '' : value}" aria-label="${esc(label)}">`;

    const fold = (key, open) => `data-fold="${key}" ${(key in folded ? folded[key] : open) ? 'open' : ''}`;

    const saveButton = (url) => `<button type="button" class="action-btn inc-save" data-save="${url}">Save</button><span class="inc-saved" role="status">${saved && saved.startsWith(url) ? 'Saved' : ''}</span>`;

    const numberRow = (url, label, value, max, job) => `<label class="inc-failed">${label} ${countBox(url, value, max, `${label}, day ${job.day}`)}</label>${saveButton(url)}`;

    function card(b, progressAvg, width) {
        const pct = Math.max(0, Math.min(100, Math.round(100 * b.day / b.of_days)));
        const candling = Object.fromEntries(b.candlings.map((c) => [c.key, c]));
        const hatched = Object.fromEntries(b.hatch_days.map((d) => [d.date, d]));
        const finish = b.hatch_days.length ? `<button class="action-btn" data-finish="${b.id}" data-total="${b.hatched}" ${b.can_finish ? '' : 'disabled'}>Batch finished</button> ` : '';
        return `<details class="inc-card ${b.due.length ? 'inc-due' : ''}" ${fold(b.id, true)}><summary><strong>${esc(b.serial)} ${typeLabel(b)}: ${b.eggs_set} eggs, day ${Math.max(0, b.day)} of ${b.of_days} (${esc(b.stage)})</strong></summary>
            <div class="inc-head"><span>${finish}<button class="action-btn" data-edit="${b.id}">Edit</button> <button class="action-btn delete-btn" data-del="${b.id}">Delete</button></span></div>
            <form class="inc-form" data-edit-form="${b.id}" style="display:none">
                <label>Number of eggs <input name="eggs" type="number" min="1" value="${b.eggs_set}" required></label>
                <label>Eggs put in at <input name="when" type="datetime-local" value="${b.set_at.slice(0, 16)}" required></label>
                <button type="submit" class="action-btn add-btn">Save changes</button>
                <button type="button" class="action-btn" data-edit-cancel>Cancel</button>
            </form>
            <div class="inc-bar-bg"><div class="inc-bar-fg" style="width:${pct}%"></div></div>
            <div class="inc-note">Expected hatch: <strong>${dayText(b.hatch_date, { weekday: 'long', day: 'numeric', month: 'long' })}</strong>. Now: ${esc(b.temp)}, humidity ${esc(b.humidity_now)}, turning ${esc(b.turning)}.${b.incubator ? ' Incubator: ' + esc(b.incubator) + '.' : ''}</div>
            ${b.notes ? `<div class="inc-note">${esc(b.notes)}</div>` : ''}
            ${b.hatch_days.length ? `<div class="inc-note"><strong>${b.hatched} hatched</strong>, ${b.failed} failed at candling, ${b.eggs_left == null ? '?' : b.eggs_left} eggs left.
                ${b.can_finish ? '' : `Batch finished can be pressed from ${dayText(b.finish_from)}.`} The batch finishes by itself after ${dayText(b.finish_by)}.</div>` : ''}
            <ul class="inc-jobs">${b.schedule.map((s) => `<li class="${s.done ? 'inc-done' : s.overdue ? 'inc-overdue' : ''}"><label>
                ${s.key === 'finish' ? '' : `<input type="checkbox" data-tick="${b.id}|${s.key}" ${s.done ? 'checked' : ''}>`}
                <span class="inc-job"><strong>${dayText(s.date)}</strong> day ${s.day}: ${esc(s.title)}</span></label>
                ${candling[s.key] ? numberRow(`${b.id}/candling/${s.key}`, 'Failed eggs removed', candling[s.key].failed, b.eggs_set, s) : ''}
                ${s.key.startsWith('hatch') && hatched[s.date] ? numberRow(`${b.id}/hatch/${s.date}`, 'Hatchlings', hatched[s.date].hatched, b.eggs_set, s) : ''}
                ${s.done ? '' : `<div class="inc-note">${esc(s.detail)}</div>`}</li>`).join('')}</ul>${progressChart(b, progressAvg[b.egg_type], width)}</details>`;
    }

    // A finished batch: totals, candlings, chicks per day against the average of all finished batches.
    function finishedCard(b, average, progressAvg, width, open) {
        const n = (v) => v == null ? 'not recorded' : v;
        const avg = (d) => average.days.length ? average.days[d].toFixed(1) : '';
        return `<details class="inc-card" ${fold(b.id, open)}><summary><strong>${esc(b.serial)} ${typeLabel(b)}: ${n(b.hatched)}${b.hatched == null ? '' : ' hatched'} of ${b.eggs_set} eggs${b.hatch_rate == null ? '' : ` (${b.hatch_rate}%)`}</strong>, set ${dayText(b.set_at.slice(0, 10), { day: 'numeric', month: 'short', year: 'numeric' })}</summary>
            ${b.incubator ? `<div class="inc-note">Incubator: ${esc(b.incubator)}</div>` : ''}${b.notes ? `<div class="inc-note">${esc(b.notes)}</div>` : ''}
            <table class="inc-table inc-side"><tr><th>Eggs in batch</th><td>${b.eggs_set}</td></tr>
                ${b.candlings.map((c) => `<tr><th>Failed at day ${c.day} candling</th><td>${n(c.failed)}</td></tr>`).join('')}
                <tr><th>Failed at candling, total</th><td>${b.failed}</td></tr>
                <tr><th>Chicks hatched, total</th><td>${n(b.hatched)}</td></tr>
                <tr><th>Did not hatch (eggs set minus hatched)</th><td>${n(b.not_hatched)}</td></tr></table>
            ${b.daily_records ? chart(b, average, width) + `<details><summary>Numbers for each day</summary><table class="inc-table"><tr><th>Day</th><th>Hatched</th><th>Average</th></tr>
                ${b.hatch_days.map((d) => `<tr><td>${dayText(d.date)}${d.day ? '' : ' (due)'}</td><td>${n(d.hatched)}</td><td>${avg(d.day)}</td></tr>`).join('')}</table></details>`
            : '<div class="inc-note">Finished before daily records were kept, so there is no graph.</div>'}${progressChart(b, progressAvg[b.egg_type], width)}</details>`;
    }

    const DAYS = 15;                    // the due date and the 14 days after it
    const perDay = (b) => b.hatch_days.map((d) => d.hatched || 0);
    const avgKey = (average) => `<span><i class="inc-k-avg"></i>Average of ${average.batches} finished batch${average.batches === 1 ? '' : 'es'}</span>`;

    function chart(b, average, W) {
        return `<div class="inc-legend"><span><i class="inc-k inc-s0"></i>This batch</span>${avgKey(average)}</div>` + plot([{ name: 'This batch', slot: 0, values: perDay(b) }], average.days, W, { bars: true });
    }

    // Folded at the bottom of every batch: every day since the eggs went in, against the average of all batches of that breed.
    function progressChart(b, avg, W) {
        const p = b.progress, day = p.good.length - 1;
        if (day < 0) return '';
        const code = b.serial.slice(0, 2), compare = avg.batches > 1, end = Math.max(b.of_days + 4, day);
        const line = (name, slot, own, mean) => [...(compare ? [{ name: name + ', average', slot, values: mean.slice(0, end + 1), dash: true }] : []), { name, slot, values: own }];
        const now = (name, own, mean) => `${name} <strong>${Math.round(own[day])}%</strong>${compare ? ` (average ${Math.round(mean[day])}%)` : ''}`;
        return `<details class="inc-progress" ${fold('progress-' + b.id, false)}><summary>Daily progress chart</summary>
            <div class="inc-note">Percent of the eggs set, each day since they went in. Day ${day}: ${now('still good', p.good, avg.good)}, ${now('hatched', p.hatched, avg.hatched)}.</div>
            <div class="inc-legend"><span><i class="inc-k inc-s0"></i>Still good</span><span><i class="inc-k inc-s1"></i>Hatched</span>${compare ? `<span><i class="inc-k-avg"></i>Average of all ${avg.batches} ${code} batches</span>` : `<span>The average appears with a second ${code} batch</span>`}</div>
            ${plot([...line('Still good', 0, p.good, avg.good), ...line('Hatched', 1, p.hatched, avg.hatched)], [], W - 20, { unit: '%', dots: false, count: end + 1,
                xText: (i) => (i === b.of_days ? 'Due' : i % 7 ? '' : i), xLabel: 'Days since the eggs went in', dayName: (i) => 'Day ' + i, label: 'Percent of eggs still good and hatched each day since the eggs went in' })}</details>`;
    }

    // series: [{name, slot, values}] chicks per day after the due date; avg, the same for the average, is the dashed line. bars: one batch as bars, else lines.
    function plot(series, avg, W, { bars = false, dots = true, unit = '', count = DAYS, xText = (i) => i || 'Due', xLabel = 'Days after the due date',
        dayName = (i) => (i ? `Day ${i} after due` : 'Due day'), label = 'Chicks hatched each day after the due date' } = {}) {
        const H = 230, L = unit ? 38 : 30, T = 12, B = 40, slot = (W - L - 8) / count, days = [...Array(count).keys()];
        const peak = Math.max(1, ...avg, ...series.flatMap((s) => s.values)), step = Math.ceil(peak / 4), top = step * Math.ceil(peak / step);
        const x = (i) => L + slot * (i + 0.5), y = (v) => T + (H - T - B) * (1 - v / top), bw = Math.min(24, slot * 0.6);
        const ticks = []; for (let v = 0; v <= top; v += step) ticks.push(v);
        const bar = (v, i) => { const r = Math.min(4, y(0) - y(v)); return v ? `<path d="M${x(i) - bw / 2},${y(0)}V${y(v) + r}q0,${-r} ${r},${-r}h${bw - 2 * r}q${r},0 ${r},${r}V${y(0)}z"/>` : ''; };
        const line = (vals) => `<polyline points="${vals.map((v, i) => x(i) + ',' + y(v)).join(' ')}"/>`;
        const tip = (i) => dayName(i) + series.map((s) => `\n${s.name}: ${i < s.values.length ? s.values[i] + unit : 'not reached yet'}`).join('') + (avg.length ? `\nAverage: ${avg[i].toFixed(1)}${unit}` : '');
        return `<svg class="inc-chart" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${label}, against the average of finished batches">
            ${ticks.map((v) => `<line class="inc-c-grid" x1="${L}" x2="${W - 8}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${v}${unit}</text>`).join('')}
            ${bars ? series.map((s) => `<g class="inc-c-bar inc-s${s.slot}">${s.values.map(bar).join('')}</g>`).join('') : ''}
            <g class="inc-c-avg">${line(avg)}</g>
            ${bars ? '' : series.map((s) => `<g class="inc-c-line inc-s${s.slot} ${s.dash ? 'inc-c-dash' : ''}">${line(s.values)}${s.dash ? '' : s.values.map((v, i) => (dots || i === s.values.length - 1) && `<circle cx="${x(i)}" cy="${y(v)}" r="4"/>`).filter(Boolean).join('')}</g>`).join('')}
            ${days.map((i) => `<text x="${x(i)}" y="${H - B + 16}" text-anchor="middle">${xText(i)}</text>`).join('')}
            <text x="${(L + W) / 2}" y="${H - 6}" text-anchor="middle">${xLabel}</text>
            ${days.map((i) => `<rect class="inc-c-hit" x="${x(i) - slot / 2}" y="${T}" width="${slot}" height="${H - T - B}"><title>${esc(tip(i))}</title></rect>`).join('')}</svg>`;
    }

    // Any batch that is hatching or finished, up to three at a time, next to the average of all finished ones.
    function renderCompare(el, batches, average, W) {
        const can = batches.filter((b) => b.closed || b.hatch_days.length).sort((a, b) => b.set_at.localeCompare(a.set_at));
        if (!can.length) return;
        const byId = Object.fromEntries(can.map((b) => [b.id, b]));
        picked = (picked || [can[0].id, can[1] && can[1].id, null]).map((id) => (byId[id] ? id : null));
        const name = (b) => `${b.serial} ${guide.species[b.egg_type] ? guide.species[b.egg_type].label : b.egg_type}, set ${dayText(b.set_at.slice(0, 10), { day: 'numeric', month: 'short', year: 'numeric' })}`;
        const draw = () => {
            const sel = picked.map((id, slot) => ({ b: byId[id], slot })).filter((s) => s.b), full = sel.length === picked.length;
            const n = (v) => (v == null ? '-' : v), pct = (v) => (v == null ? '-' : Math.round(v) + '%');
            const row = (label, of, avg) => `<tr><th>${label}</th>${sel.map((s) => `<td>${of(s.b)}</td>`).join('')}<td>${avg}</td></tr>`;
            const candleDays = [...new Set([...sel.flatMap((s) => s.b.candlings.map((c) => c.day)), ...Object.keys(average.candlings).map(Number)])].sort((a, b) => a - b);
            const failedOn = (b, d) => { const c = b.candlings.find((k) => k.day === d); return n(c && c.failed); };
            const shown = [...Array(DAYS).keys()].filter((i) => average.days[i] || sel.some((s) => s.b.hatch_days[i] && s.b.hatch_days[i].hatched != null));
            const lines = sel.filter((s) => s.b.daily_records);
            el.innerHTML = `<details class="inc-card" ${fold('compare', true)}><summary><strong>Compare batches</strong></summary><div class="inc-note">Pick up to three.</div>
                <div class="inc-pick">${can.map((b) => { const i = picked.indexOf(b.id); return `<label><input type="checkbox" data-pick="${b.id}" ${i >= 0 ? 'checked' : full ? 'disabled' : ''}>${i >= 0 ? `<i class="inc-k inc-s${i}"></i>` : ''}${esc(name(b))}${b.closed ? '' : ' (still hatching)'}</label>`; }).join('')}</div>
                <div class="inc-legend">${lines.map((s) => `<span><i class="inc-k inc-s${s.slot}"></i>${esc(s.b.serial)}</span>`).join('')}${average.batches ? avgKey(average) : '<span>No finished batch to average yet</span>'}</div>
                ${plot(lines.map((s) => ({ name: s.b.serial, slot: s.slot, values: perDay(s.b) })), average.days, W)}
                ${sel.some((s) => !s.b.daily_records) ? '<div class="inc-note">A batch finished before daily records were kept has no line.</div>' : ''}
                <div class="inc-scroll"><table class="inc-table inc-side"><tr><th></th>${sel.map((s) => `<th><i class="inc-k inc-s${s.slot}"></i>${esc(s.b.serial)}</th>`).join('')}<th>Average</th></tr>
                    ${row('Eggs in batch', (b) => b.eggs_set, n(average.eggs_set))}
                    ${candleDays.map((d) => row(`Failed, day ${d} candling`, (b) => failedOn(b, d), n(average.candlings[d]))).join('')}
                    ${row('Failed, total', (b) => b.failed, n(average.failed))}
                    ${shown.map((i) => row(i ? `Hatched, day ${i} after due` : 'Hatched, due day', (b) => n(b.hatch_days[i] && b.hatch_days[i].hatched), average.days.length ? average.days[i].toFixed(1) : '-')).join('')}
                    ${row('Hatched, total', (b) => n(b.hatched), n(average.hatched))}
                    ${row('Did not hatch', (b) => (b.closed ? n(b.not_hatched) : '-'), n(average.not_hatched))}
                    ${row('Hatch rate', (b) => pct(b.hatch_rate), pct(average.hatch_rate))}</table></div></details>`;
            el.firstChild.ontoggle = () => { folded.compare = el.firstChild.open; };
            el.querySelectorAll('[data-pick]').forEach((c) => c.onchange = () => {
                const id = +c.dataset.pick;
                picked[picked.indexOf(c.checked ? null : id)] = c.checked ? id : null;
                draw();
            });
        };
        draw();
    }

    function setup() {
        const tabs = document.getElementById('section-tabs');
        if (!tabs || document.getElementById('tools-section')) return;
        const tab = document.createElement('button');
        tab.className = 'section-tab'; tab.dataset.section = 'tools'; tab.innerHTML = '<i class="fa-solid fa-toolbox"></i> Tools';
        tabs.appendChild(tab);
        const sec = document.createElement('div');
        sec.id = 'tools-section'; sec.className = 'section-content'; sec.style.display = 'none';
        sec.innerHTML = '<div class="inc-tools">' + Object.entries(TOOLS).map(([k, t]) => `<button class="filter-btn active" data-tool="${k}"><i class="fa-solid ${t.icon}"></i> ${t.label}</button>`).join('') + '</div><div id="tool-body"></div>';
        tabs.parentNode.insertBefore(sec, tabs.nextSibling);
        const show = (k) => TOOLS[k].render(sec.querySelector('#tool-body')).catch((e) => { sec.querySelector('#tool-body').textContent = 'Could not load: ' + e.message; });
        sec.querySelectorAll('[data-tool]').forEach((b) => b.onclick = () => show(b.dataset.tool));
        // script.js hides its own four sections when any tab is clicked; this hides/shows the Tools one.
        document.querySelectorAll('.section-tab').forEach((t) => t.addEventListener('click', () => {
            const on = t.dataset.section === 'tools';
            sec.style.display = on ? 'block' : 'none';
            if (!on) return;       // the other tabs are handled by script.js; the Tools tab is ours: do what script.js does for a tab
            document.querySelectorAll('.section-tab').forEach((x) => x.classList.toggle('active', x === t));
            ['livestock-section', 'assets-section', 'chemicals-section', 'calendar-section', 'livestock-list', 'assets-list'].forEach((id) => { const el = document.getElementById(id); if (el) el.style.display = 'none'; });
            document.querySelector('.heading-container h2').textContent = 'Tools';
            show('incubator');
        }));
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => setTimeout(setup, 0)); else setTimeout(setup, 0);
})();
