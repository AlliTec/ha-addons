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
        const batches = await j('incubation');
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
            ${open.length ? open.map(card).join('') : '<p class="inc-note">No batches in the incubator.</p>'}
            ${shut.length ? '<h4>Finished batches</h4>' + shut.map(card).join('') : ''}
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
            const n = prompt('How many hatched? (leave empty if unknown)');
            if (n === null) return;
            try { await send('PUT', `incubation/${el.dataset.finish}/result`, { hatched: n === '' ? null : +n, closed: true }); renderIncubator(box); } catch (err) { alert(err.message); }
        });
        box.querySelectorAll('[data-del]').forEach((el) => el.onclick = async () => {
            if (!confirm('Delete this batch and its record?')) return;
            try { await send('DELETE', 'incubation/' + el.dataset.del); renderIncubator(box); } catch (err) { alert(err.message); }
        });
    }

    function card(b) {
        const label = guide.species[b.egg_type] ? guide.species[b.egg_type].label : b.egg_type;
        const pct = Math.max(0, Math.min(100, Math.round(100 * b.day / b.of_days)));
        const hatch = new Date(b.hatch_date + 'T12:00').toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' });
        const head = b.closed ? `${esc(label)}: ${b.eggs_set} eggs, ${b.hatched == null ? 'result not recorded' : b.hatched + ' hatched'}`
            : `${esc(label)}: ${b.eggs_set} eggs, day ${Math.max(0, b.day)} of ${b.of_days} (${esc(b.stage)})`;
        return `<div class="inc-card ${b.due.length ? 'inc-due' : ''}">
            <div class="inc-head"><strong>${head}</strong>
                <span>${b.closed ? '' : `<button class="action-btn" data-finish="${b.id}">Record hatch</button> `}<button class="action-btn delete-btn" data-del="${b.id}">Delete</button></span></div>
            ${b.closed ? '' : `<div class="inc-bar-bg"><div class="inc-bar-fg" style="width:${pct}%"></div></div>
            <div class="inc-note">Expected hatch: <strong>${hatch}</strong>. Now: ${esc(b.temp)}, humidity ${esc(b.humidity_now)}, turning ${esc(b.turning)}.${b.incubator ? ' Incubator: ' + esc(b.incubator) + '.' : ''}</div>`}
            ${b.notes ? `<div class="inc-note">${esc(b.notes)}</div>` : ''}
            <ul class="inc-jobs">${b.schedule.map((s) => `<li class="${s.done ? 'inc-done' : s.overdue ? 'inc-overdue' : ''}"><label>
                <input type="checkbox" data-tick="${b.id}|${s.key}" ${s.done ? 'checked' : ''} ${b.closed ? 'disabled' : ''}>
                <strong>${new Date(s.date + 'T12:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}</strong> day ${s.day}: ${esc(s.title)}</label>
                ${s.done || b.closed ? '' : `<div class="inc-note">${esc(s.detail)}</div>`}</li>`).join('')}</ul></div>`;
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
