// Farm Assistant > Tools (2026-12-21). The first tool is the incubator. Add later tools as another <div class="tool-panel"> and a TOOLS entry.
(function () {
    const API = (p) => 'api/' + p;      // relative: works behind HA ingress
    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    let guide = null;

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
        const { batches, average } = await j('incubation');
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
            ${open.length ? open.map((b) => card(b)).join('') : '<p class="inc-note">No batches in the incubator.</p>'}
            ${shut.length ? `<h4>Finished batches (${shut.length})</h4>` + shut.map((b, i) => finishedCard(b, average, width, i === 0)).join('') : ''}
            <details class="inc-guide"><summary>Settings and tips (from extension-service tables)</summary>
                <table class="inc-table"><tr><th></th><th>Days</th><th>Temp (forced air)</th><th>Humidity</th><th>Lockdown humidity</th><th>Stop turning</th><th>Candle on days</th></tr>
                ${Object.values(guide.species).map((s) => `<tr><td>${esc(s.label)}</td><td>${s.range[0] === s.range[1] ? s.days : s.range.join('-')}</td><td>${s.temp_c} C / ${s.temp_f} F</td><td>${esc(s.humidity)}</td><td>${esc(s.lockdown_humidity)}</td><td>day ${s.stop_turning}</td><td>${s.candle.join(', ')}</td></tr>`).join('')}</table>
                <ul>${guide.tips.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>
                <p class="inc-note">${Object.values(guide.species).map((s) => esc(s.label) + ': ' + esc(s.sources)).join('<br>')}<br>Follow your incubator's own manual first; it knows its own sensors.</p>
            </details>`;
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
            try { await send('PUT', `incubation/${el.dataset.count}`, { count: +el.value }); renderIncubator(box); } catch (err) { alert('Not saved: ' + err.message); el.value = el.defaultValue; }
        });
        box.querySelectorAll('[data-del]').forEach((el) => el.onclick = async () => {
            if (!confirm('Delete this batch and its record?')) return;
            try { await send('DELETE', 'incubation/' + el.dataset.del); renderIncubator(box); } catch (err) { alert(err.message); }
        });
    }

    const typeLabel = (b) => esc(guide.species[b.egg_type] ? guide.species[b.egg_type].label : b.egg_type);
    const dayText = (iso, opts) => new Date(iso + 'T12:00').toLocaleDateString(undefined, opts || { weekday: 'short', day: 'numeric', month: 'short' });
    const countBox = (url, value, max, label) => `<input class="inc-count" type="number" min="0" ${max ? `max="${max}"` : ''} step="1" inputmode="numeric" data-count="${url}" value="${value == null ? '' : value}" aria-label="${esc(label)}">`;

    function card(b) {
        const pct = Math.max(0, Math.min(100, Math.round(100 * b.day / b.of_days)));
        const candling = Object.fromEntries(b.candlings.map((c) => [c.key, c]));
        const finish = b.hatch_days.length ? `<button class="action-btn" data-finish="${b.id}" data-total="${b.hatched}" ${b.can_finish ? '' : 'disabled'}>Batch finished</button> ` : '';
        return `<div class="inc-card ${b.due.length ? 'inc-due' : ''}">
            <div class="inc-head"><strong>${typeLabel(b)}: ${b.eggs_set} eggs, day ${Math.max(0, b.day)} of ${b.of_days} (${esc(b.stage)})</strong>
                <span>${finish}<button class="action-btn delete-btn" data-del="${b.id}">Delete</button></span></div>
            <div class="inc-bar-bg"><div class="inc-bar-fg" style="width:${pct}%"></div></div>
            <div class="inc-note">Expected hatch: <strong>${dayText(b.hatch_date, { weekday: 'long', day: 'numeric', month: 'long' })}</strong>. Now: ${esc(b.temp)}, humidity ${esc(b.humidity_now)}, turning ${esc(b.turning)}.${b.incubator ? ' Incubator: ' + esc(b.incubator) + '.' : ''}</div>
            ${b.notes ? `<div class="inc-note">${esc(b.notes)}</div>` : ''}
            ${b.hatch_days.length ? `<div class="inc-hatch"><strong>Chicks hatched each day</strong>
                <div class="inc-days">${b.hatch_days.map((d) => `<label>${dayText(d.date)}${d.day ? '' : ' (due)'} ${countBox(`${b.id}/hatch/${d.date}`, d.hatched, b.eggs_set, 'Chicks hatched ' + d.date)}</label>`).join('')}</div>
                <div class="inc-note"><strong>${b.hatched} hatched</strong>, ${b.failed} failed at candling, ${b.not_hatched == null ? '?' : b.not_hatched} eggs left.
                ${b.can_finish ? '' : `Batch finished can be pressed from ${dayText(b.finish_from)}.`} The batch finishes by itself after ${dayText(b.finish_by)}.</div></div>` : ''}
            <ul class="inc-jobs">${b.schedule.map((s) => `<li class="${s.done ? 'inc-done' : s.overdue ? 'inc-overdue' : ''}"><label>
                ${s.key === 'finish' ? '' : `<input type="checkbox" data-tick="${b.id}|${s.key}" ${s.done ? 'checked' : ''}>`}
                <span class="inc-job"><strong>${dayText(s.date)}</strong> day ${s.day}: ${esc(s.title)}</span></label>
                ${candling[s.key] ? `<label class="inc-failed">Failed eggs removed ${countBox(`${b.id}/candling/${s.key}`, candling[s.key].failed, b.eggs_set, 'Failed eggs, day ' + s.day)}</label>` : ''}
                ${s.done ? '' : `<div class="inc-note">${esc(s.detail)}</div>`}</li>`).join('')}</ul></div>`;
    }

    // A finished batch: totals, candlings, chicks per day against the average of all finished batches.
    function finishedCard(b, average, width, open) {
        const n = (v) => v == null ? 'not recorded' : v;
        const avg = (d) => average.days.length ? average.days[d].toFixed(1) : '';
        return `<details class="inc-card" ${open ? 'open' : ''}><summary><strong>${typeLabel(b)}: ${n(b.hatched)}${b.hatched == null ? '' : ' hatched'} of ${b.eggs_set} eggs${b.hatch_rate == null ? '' : ` (${b.hatch_rate}%)`}</strong>, set ${dayText(b.set_at.slice(0, 10), { day: 'numeric', month: 'short', year: 'numeric' })}</summary>
            ${b.incubator ? `<div class="inc-note">Incubator: ${esc(b.incubator)}</div>` : ''}${b.notes ? `<div class="inc-note">${esc(b.notes)}</div>` : ''}
            <table class="inc-table"><tr><th>Eggs in batch</th><td>${b.eggs_set}</td></tr>
                ${b.candlings.map((c) => `<tr><th>Failed at day ${c.day} candling</th><td>${n(c.failed)}</td></tr>`).join('')}
                <tr><th>Failed at candling, total</th><td>${b.failed}</td></tr>
                <tr><th>Chicks hatched, total</th><td>${n(b.hatched)}</td></tr>
                <tr><th>Did not hatch</th><td>${n(b.not_hatched)}</td></tr></table>
            ${b.daily_records ? chart(b, average, width) + `<details><summary>Numbers for each day</summary><table class="inc-table"><tr><th>Day</th><th>Hatched</th><th>Average</th></tr>
                ${b.hatch_days.map((d) => `<tr><td>${dayText(d.date)}${d.day ? '' : ' (due)'}</td><td>${n(d.hatched)}</td><td>${avg(d.day)}</td></tr>`).join('')}</table></details>`
            : '<div class="inc-note">Finished before daily records were kept, so there is no graph.</div>'}</details>`;
    }

    function chart(b, average, W) {
        const H = 230, L = 30, T = 12, B = 40, days = average.days.length, slot = (W - L - 8) / days;
        const mine = average.days.map((_, i) => (b.hatch_days[i] && b.hatch_days[i].hatched) || 0);
        const step = Math.max(1, Math.ceil(Math.max(...mine, ...average.days) / 4)), top = step * Math.max(1, Math.ceil(Math.max(...mine, ...average.days) / step));
        const x = (i) => L + slot * (i + 0.5), y = (v) => T + (H - T - B) * (1 - v / top), bw = Math.min(24, slot * 0.6);
        const ticks = []; for (let v = 0; v <= top; v += step) ticks.push(v);
        const bar = (v, i) => { const r = Math.min(4, y(0) - y(v)); return v ? `<path class="inc-c-bar" d="M${x(i) - bw / 2},${y(0)}V${y(v) + r}q0,${-r} ${r},${-r}h${bw - 2 * r}q${r},0 ${r},${r}V${y(0)}z"/>` : ''; };
        return `<div class="inc-legend"><span><i class="inc-k-bar"></i>This batch</span><span><i class="inc-k-avg"></i>Average of ${average.batches} finished batch${average.batches === 1 ? '' : 'es'}</span></div>
            <svg class="inc-chart" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Chicks hatched each day after the due date, this batch against the average">
            ${ticks.map((v) => `<line class="inc-c-grid" x1="${L}" x2="${W - 8}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join('')}
            ${mine.map(bar).join('')}
            <polyline class="inc-c-avg" points="${average.days.map((v, i) => x(i) + ',' + y(v)).join(' ')}"/>
            ${average.days.map((v, i) => `<circle class="inc-c-dot" cx="${x(i)}" cy="${y(v)}" r="4"/>`).join('')}
            ${mine.map((_, i) => `<text x="${x(i)}" y="${H - B + 16}" text-anchor="middle">${i || 'Due'}</text>`).join('')}
            <text x="${(L + W) / 2}" y="${H - 6}" text-anchor="middle">Days after the due date</text>
            ${mine.map((v, i) => `<rect class="inc-c-hit" x="${x(i) - slot / 2}" y="${T}" width="${slot}" height="${H - T - B}"><title>${i ? 'Day ' + i + ' after due' : 'Due day'}: ${v} hatched, average ${average.days[i].toFixed(1)}</title></rect>`).join('')}</svg>`;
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
