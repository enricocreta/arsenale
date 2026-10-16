// What-if panel: recompute the confirmed European share for any set of swaps and confirmations.
// It never touches the audit's own figures above: those stay what the file says today.
// Same arithmetic as optimizer.py: a swap adds value x (1 + premium) to eligible and value x premium to the total.
(function () {
  const el = document.getElementById('audit-data');
  if (!el) return;
  const d = JSON.parse(el.textContent);
  const byRow = Object.fromEntries(d.candidates.map(c => [c.row, c]));
  const conf = Object.fromEntries(d.confirmations.map(c => [c.row, c]));
  const eur = v => '€' + Math.round(v).toLocaleString('en-US');
  const pct = v => (v * 100).toFixed(1) + '%';

  document.querySelectorAll('.w-swap').forEach(cb => {
    if (d.planRows.includes(Number(cb.dataset.row))) cb.checked = true;
  });

  function recompute() {
    let total = d.totals.total, eligible = d.totals.confirmed, added = 0, months = 0;
    const swapped = new Set();
    document.querySelectorAll('.w-swap:checked').forEach(cb => {
      const row = Number(cb.dataset.row), c = byRow[row];
      const sel = document.querySelector(`.w-sub[data-row="${row}"]`);
      const s = c.substitutes[sel ? Number(sel.value) : 0];
      const extra = c.value * s.premium_pct;
      total += extra; eligible += c.value + extra; added += extra;
      months = Math.max(months, s.requal_months);
      swapped.add(row);
    });
    document.querySelectorAll('.w-conf:checked').forEach(cb => {
      const row = Number(cb.dataset.row);
      if (!swapped.has(row) && conf[row]) eligible += conf[row].value;
    });
    const share = total ? eligible / total : 0;
    document.getElementById('w-share').textContent = pct(share);
    document.getElementById('w-cost').textContent = '+' + eur(added);
    document.getElementById('w-months').textContent = months ? months + ' months' : 'none';
    const v = document.getElementById('w-verdict');
    const ok = share >= d.threshold, onTarget = share >= d.target;
    v.textContent = onTarget ? 'Meets the target' : ok ? 'Passes, below the safety margin' : 'Below the threshold';
    v.className = onTarget ? 'ok' : ok ? 'warn' : 'bad';
  }

  document.querySelectorAll('.w-swap, .w-sub, .w-conf').forEach(x => x.addEventListener('change', recompute));
  recompute();
})();
