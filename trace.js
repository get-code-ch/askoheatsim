// Onglet Échanges Modbus : trames brutes entre les clients (Home Assistant) et le simulateur.
(() => {
  const MAX = 3000;
  let frames = [], last = 0, paused = false, selected = null, pending = 0, cleared = 0;
  const known = new Set();

  // Trame hexadécimale : en-tête MBAP (7 octets) grisé, code fonction en gras. Les espaces entre
  // octets sont sécables : une longue réponse se replie dans la colonne.
  function hexHtml(hex) {
    if (!hex) return '';
    const b = hex.match(/../g);
    return `<span class="mbap">${b.slice(0, 7).join(' ')}</span> <span class="fc">${b[7] || ''}</span> ${b.slice(8).join(' ')}`;
  }

  // ------------------------------------------------------------ table des registres (doc Askoma v1.16)
  // type : u16, s16, f32 (2 mots), str (n mots), st624, st626, st632, step, b255, r502, r504
  const RM = {};
  const def = (a, name, type, unit = '', n = 1) => { RM[a] = {name, type, unit, n}; };
  def(0, 'numéro de série', 'str', '', 16); def(300, 'numéro de série', 'str', '', 16);
  [1, 2, 3, 4].forEach(i => def(98 + 2 * i, `sonde ${i}${i === 1 ? ' (haut)' : ''}`, 'u16', '°C'));
  def(108, 'mode secours', 'b255'); def(109, 'état', 'st624'); def(110, 'puissance', 'u16', 'W');
  def(200, 'étage commandé', 'step'); def(201, 'consigne', 's16', 'W'); def(202, 'injection', 's16', 'W');
  def(316, 'état', 'st624'); def(317, 'puissance', 'u16', 'W');
  def(318, 'étage commandé', 'step'); def(319, 'consigne', 's16', 'W'); def(320, 'injection', 's16', 'W');
  def(321, 'mode secours', 'b255'); def(322, 'contact PAC', 'b255');
  def(323, 'entrée 0-10 V', 'f32', 'V', 2);
  ['sonde 0 (bride)', 'sonde 1 (haut)', 'sonde 2', 'sonde 3', 'sonde 4'].forEach((n, i) => def(325 + 2 * i, n, 'f32', '°C', 2));
  def(335, 'réservé', 'f32', '', 2);
  // bloc paramètres 400-455
  def(400, 'numéro de série', 'str', '', 16); def(416, 'type', 'u16');
  def(417, 'puissance R1', 'u16', 'W'); def(418, 'puissance R2', 'u16', 'W'); def(419, 'puissance R3', 'u16', 'W');
  def(420, 'numéro d\'article', 'str', '', 8); def(428, 'désignation', 'str', '', 16);
  def(444, 'version logicielle', 'str', '', 3); def(447, 'version matérielle', 'str', '', 3);
  def(450, 'puissance R4', 'u16', 'W'); def(451, 'puissance R5', 'u16', 'W'); def(452, 'puissance R6', 'u16', 'W');
  def(453, 'nombre d\'étages', 'u16'); def(454, 'nombre de résistances', 'u16'); def(455, 'puissance max', 'u16', 'W');
  // bloc configuration 500-599 (principaux)
  def(500, 'anti-rebond relais', 'u16', 's'); def(501, 'post-circulation pompe', 'u16', 's');
  def(507, 'volume du ballon', 'u16', 'L'); def(509, 'réglages légionelles', 'u16');
  def(511, 'montée légionelles max', 'u16', 'min'); def(512, 'légionelles : heure', 'u16', 'h'); def(513, 'légionelles : minute', 'u16', 'min');
  def(521, 'personnes', 'u16'); def(522, 'texte libre', 'str', '', 16);
  def(539, 'délai injection', 'u16', 's'); def(540, 'énergie de base injection', 'u16', 'W'); def(541, 'fuseau horaire', 's16', 'h');
  def(552, 'heures creuses : début h', 'u16'); def(553, 'heures creuses : début min', 'u16');
  def(554, 'heures creuses : fin h', 'u16'); def(555, 'heures creuses : fin min', 'u16');
  def(556, 'hystérésis 0-10 V', 'f32', 'V', 2);
  for (let k = 0; k < 8; k++) { def(558 + 4 * k, `seuil 0-10 V n° ${k}`, 'f32', 'V', 2); def(560 + 4 * k, `étage du seuil ${k}`, 'u16'); def(561 + 4 * k, `limite du seuil ${k}`, 'u16', '°C'); }
  def(590, 'étage contact PAC ouvert', 'u16'); def(591, 'étage contact PAC fermé', 'u16'); def(592, 'étage secours', 'u16');
  def(593, 'hystérésis de température', 'u16', '°C'); def(594, 'sonde de régulation', 'u16');
  def(596, 'limite étage', 'u16', '°C'); def(597, 'limite consigne / injection', 'u16', '°C');
  def(598, 'limite heures creuses', 'u16', '°C'); def(599, 'limite PAC / secours', 'u16', '°C');
  def(502, 'entrées autorisées', 'r502'); def(503, 'arrêt après chauffe continue', 'u16', 'min');
  def(504, 'arrêt automatique', 'r504'); def(510, 'température légionelles', 'u16', '°C');
  def(595, 'température minimale', 'u16', '°C');
  def(624, 'état', 'st624'); def(625, 'puissance', 'u16', 'W'); def(626, 'entrée qui pilote', 'st626');
  def(631, 'erreurs', 'u16'); def(632, 'état des sondes', 'st632');
  [4, 3, 2, 1, 0].forEach((i, k) => def(634 + k, `sonde ${i}`, 'u16', '°C'));
  def(639, 'étage demandé par le 0-10 V', 'u16');
  // bloc données 600-697 (compteurs en uint32)
  [['durée de fonctionnement', 600], ['durée R1', 602], ['durée R2', 604], ['durée R3', 606], ['durée pompe', 608], ['durée vanne', 610]]
    .forEach(([n, a]) => def(a, n, 'u32', 'min', 2));
  [1, 2, 3, 4].forEach(i => def(610 + 2 * i, `commutations relais ${i}`, 'u32', '', 2));
  def(627, 'état légionelles', 'u16'); def(628, 'depuis dernière désinfection', 'u32', 'min', 2);
  def(640, 'limite de température en vigueur', 'u16', '°C');
  def(641, 'arrêt auto dans', 'u32', 'min', 2); def(643, 'fin du secours dans', 'u32', 'min', 2); def(645, 'démarrages', 'u32', '', 2);
  ['étage', 'consigne', 'injection', 'contact PAC', '0-10 V', 'secours', 'légionelles', 'heures creuses', 'temp. minimale'].forEach((n, i) => {
    def(647 + 2 * i, `durée ${n}`, 'u32', 'min', 2); def(679 + 2 * i, `activations ${n}`, 'u32', '', 2); });
  for (let i = 1; i <= 7; i++) def(663 + 2 * i, `durée étage ${i}`, 'u32', 'min', 2);
  def(697, 'température max mesurée', 'u16', '°C');
  [4, 3, 2, 1, 0].forEach((i, k) => def(706 + 2 * k, `sonde ${i}`, 'f32', '°C', 2));
  def(716, 'entrée 0-10 V', 'f32', 'V', 2);

  const s16v = v => v & 0x8000 ? v - 0x10000 : v;
  const h4 = v => v.toString(16).padStart(4, '0');
  const nf = (v, d) => v.toLocaleString('fr-CH', {minimumFractionDigits: d, maximumFractionDigits: d});
  const f32 = (hi, lo) => { const b = new DataView(new ArrayBuffer(4)); b.setUint16(0, hi); b.setUint16(2, lo); return b.getFloat32(0); };
  const bits = (v, names) => names.map((n, i) => n && v & (1 << i) ? n : null).filter(Boolean);

  function flags624(v) {
    const r = bits(v, ['R1', 'R2', 'R3']);
    const lo = bits(v, [null, null, null, 'pompe', 'carte relais', 'courant', 'contact PAC', 'secours']);
    const hi = bits(v >> 8, ['légionelles', '0-10 V actif', 'consigne active', 'injection active', 'arrêt auto',
                              'post-circulation', 'limite de température', 'erreur']);
    return (r.length ? 'résistances ' + r.join('+') + ` (${((v & 7) * 500)} W)` : 'résistances coupées') +
      (lo.length || hi.length ? ' · ' + [...lo, ...hi].join(', ') : '');
  }
  function interpret(d, w) {
    const v = w[0];
    switch (d.type) {
      case 's16': {
        const x = s16v(v);
        if (d.name === 'injection') return `${nf(x, 0)} W ` + (x < 0 ? '(surplus injecté)' : x > 0 ? '(soutirage : arrêt)' : '');
        return `${nf(x, 0)} ${d.unit}`;
      }
      case 'u16': return `${nf(v, 0)} ${d.unit}`.trim();
      case 'u32': return w.length < 2 ? 'mot incomplet' : `${nf(w[0] * 65536 + w[1], 0)} ${d.unit}`.trim();
      case 'f32': return w.length < 2 ? 'mot incomplet' : `${nf(f32(w[0], w[1]), d.unit === '°C' ? 1 : 2)} ${d.unit}`.trim();
      case 'str': return '« ' + w.map(x => String.fromCharCode(x & 255, x >> 8)).join('').replace(/\0.*$/s, '') + ' »';   // octet faible en premier
      case 'b255': return v === 255 ? 'actif' : v === 0 ? 'inactif' : String(v);
      case 'step': return `étage ${v & 7} (${(v & 7) * 500} W)` + (v & 7 ? ' · ' + bits(v, ['R1', 'R2', 'R3']).join('+') : '');
      case 'st624': return flags624(v);
      case 'st626': return bits(v, ['température minimale', 'heures creuses', 'étage (200)', 'entrée 0-10 V', 'contact PAC',
                                    'secours', 'injection (202)', 'consigne (201)']).join(', ') || 'aucune';
      case 'st632': return `sondes ${bits(v, ['0', '1', '2', '3', '4']).join(', ') || 'aucune'}` + (v & 64 ? ' · limite atteinte' : '');
      case 'r502': return bits(v, [null, null, 'injection', 'consigne', 'étage', '0-10 V', 'contact PAC', 'secours',
                                   'heures creuses', 'temp. minimale', 'SMA SEMP', 'SENEC']).join(', ') || 'aucune';
      case 'r504': return bits(v, ['arrêt après 60 s', 'reprise auto', null, null, 'Modbus', '0-10 V', 'contact PAC', 'secours']).join(', ') || 'désactivé';
    }
    return String(v);
  }
  // Découpe une suite de registres en champs lisibles
  function fields(addr, values) {
    const out = [];
    for (let i = 0; i < values.length;) {
      const a = addr + i, d = RM[a];
      if (!d) {                               // registre sans définition : regroupe les suivants
        let j = i; while (j < values.length && !RM[addr + j]) j++;
        out.push({a: j - i > 1 ? `${a}-${addr + j - 1}` : `${a}`, name: 'non décrit', text: values.slice(i, j).every(x => !x) ? '0' : values.slice(i, j).join(', '),
                  hex: values.slice(i, j).map(h4).join(' '), dim: true});
        i = j; continue;
      }
      const n = Math.min(d.n, values.length - i);
      const w = values.slice(i, i + n);
      out.push({a: n > 1 ? `${a}-${a + n - 1}` : `${a}`, name: d.name, text: interpret(d, w), hex: w.map(h4).join(' ')});
      i += n;
    }
    return out;
  }

  function decodeHtml(f) {
    let s = `<div>${esc(f.desc)}${f.note ? ` <span class="ign">${esc(f.note)}</span>` : ''}</div>`;
    if (!f.values || f.addr === null) return s;
    const fl = fields(f.addr, f.values);
    const line = x => `<div class="fld${x.dim ? ' dim' : ''}"><span class="fa">${x.a}</span> <span class="fn">${esc(x.name)}</span> <b>${esc(x.text)}</b> <span class="fh">${x.hex.length > 24 ? x.hex.slice(0, 19) + ' …' : x.hex}</span></div>`;
    if (fl.length <= 4) return s + fl.map(line).join('');
    return s + fl.slice(0, 3).map(line).join('') +
      `<details><summary>${fl.length - 3} autres champs</summary>${fl.slice(3).map(line).join('')}</details>`;
  }
  function valuesText(f) {
    if (!f.values || f.addr === null) return '';
    return ' → ' + fields(f.addr, f.values).map(x => `${x.a} ${x.name} = ${x.text}`).join(' ; ');
  }

  function signature(f) { return [f.client, f.fc, f.addr, f.count, (f.values || []).join(',')].join('|'); }

  function visible() {
    const client = $('t-client').value, addr = $('t-addr').value.trim();
    const show = {read: $('t-reads').checked, write: $('t-writes').checked, exc: $('t-exc').checked, web: $('t-web').checked};
    const rows = [];
    for (const f of frames) {
      if (!show[f.kind]) continue;
      if (client && f.client !== client) continue;
      if (addr && !(f.addr !== null && +addr >= f.addr && +addr < f.addr + (f.count || 1))) continue;
      const prev = rows[rows.length - 1];
      if ($('t-group').checked && f.kind === 'read' && prev && prev.f.kind === 'read' && signature(prev.f) === signature(f)) {
        prev.rep++; prev.f = f; continue;
      }
      rows.push({f, rep: 1});
    }
    return rows;
  }

  function render() {
    if ($('tab-trace').hidden) return;
    const wrap = $('t-wrap');
    const atBottom = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 40;
    const rows = visible();
    $('t-body').innerHTML = rows.slice(-800).map(({f, rep}) => {
      const cls = [f.kind, f.seq === selected ? 'sel' : ''].join(' ');
      const hex = f.kind === 'web' ? '<span class="muted">(pas de trame : commande de l\'interface)</span>'
        : `<span class="hex rx"><span class="arrow">▶</span>${hexHtml(f.req)}</span><span class="hex tx"><span class="arrow">◀</span>${hexHtml(f.resp)}</span>`;
      return `<tr class="${cls}" data-seq="${f.seq}"><td>${f.t}${rep > 1 ? `<div class="rep">×${rep} identiques</div>` : ''}</td>` +
        `<td>${esc(f.client)}${f.tid !== undefined ? `<div class="rep">tid ${f.tid}</div>` : ''}</td><td class="hx">${hex}</td><td class="dec">${decodeHtml(f)}</td></tr>`;
    }).join('') || '<tr><td colspan="4" class="muted" style="padding:16px">Aucun échange pour l\'instant. Les requêtes de Home Assistant apparaîtront ici dès qu\'il se connecte au port Modbus.</td></tr>';
    if (atBottom) wrap.scrollTop = wrap.scrollHeight;
    $('t-stats').textContent = `${frames.length} transactions` + (paused && pending ? ` · ${pending} en attente` : '');
  }

  function detail(f) {
    if (!f) return;
    const lines = [];
    const part = (label, hex) => {
      if (!hex) return;
      const b = hex.match(/../g);
      const tid = parseInt(b[0] + b[1], 16), pid = parseInt(b[2] + b[3], 16), len = parseInt(b[4] + b[5], 16), unit = parseInt(b[6], 16);
      lines.push(`${label}`);
      lines.push(`  MBAP  transaction=${tid}  protocole=${pid}  longueur=${len}  unité=${unit}`);
      lines.push(`  PDU   ${b.slice(7).join(' ')}`);
      const fc = parseInt(b[7], 16);
      if (fc & 0x80) lines.push(`        fonction ${fc & 0x7f} en erreur, code d'exception ${parseInt(b[8], 16)}`);
    };
    part('▶ Requête (client → appareil)', f.req);
    part('◀ Réponse (appareil → client)', f.resp);
    if (f.values && f.addr !== null) {
      lines.push('Registres (adresse, mots hexadécimaux, interprétation) :');
      fields(f.addr, f.values).forEach(x =>
        lines.push(`  ${x.a.padEnd(8)} ${x.hex.padEnd(20)} ${x.name} : ${x.text}`));
    }
    if (f.note) lines.push('Remarque : ' + f.note);
    $('t-detail').textContent = lines.join('\n') || f.desc;
  }

  async function poll() {
    try {
      const r = await fetch('/api/frames?after=' + last);
      const d = await r.json();
      if (d.last < last) { frames = []; }        // simulateur redémarré
      if (d.cleared > cleared) {                 // trace effacée (ici ou depuis un autre navigateur)
        frames = frames.filter(f => f.seq > d.cleared); selected = null;
        if (!frames.length) $('tab-count').textContent = '';
        render();
      }
      cleared = d.cleared || 0;
      last = d.last;
      if (d.frames.length) {
        if (paused) pending += d.frames.length;
        frames.push(...d.frames);
        if (frames.length > MAX) frames = frames.slice(-MAX);
        d.frames.forEach(f => {
          if (f.client && !known.has(f.client)) {
            known.add(f.client);
            $('t-client').insertAdjacentHTML('beforeend', `<option>${esc(f.client)}</option>`);
          }
        });
        $('tab-count').textContent = `(${frames.length})`;
        if (!paused) render();
      }
    } catch (e) {}
    setTimeout(poll, 1000);
  }

  ['t-client', 't-reads', 't-writes', 't-exc', 't-web', 't-group'].forEach(id => $(id).onchange = render);
  $('t-addr').oninput = render;
  $('t-pause').onclick = () => {
    paused = !paused; pending = 0;
    $('t-pause').textContent = paused ? 'Reprendre' : 'Pause';
    $('t-pause').classList.toggle('sel', paused);
    render();
  };
  // Purge côté serveur : la trace est partagée, elle disparaît aussi pour les autres visiteurs
  $('t-clear').onclick = async () => {
    frames = []; selected = null; $('tab-count').textContent = ''; render();
    $('t-detail').innerHTML = '<span class="muted">Cliquez sur une ligne du tableau.</span>';
    try { await fetch('/api/control', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({clear_frames: true})}); } catch (e) {}
  };
  $('t-export').onclick = () => {
    const txt = frames.map(f => [f.t, f.client, f.req ? '> ' + f.req : '', f.resp ? '< ' + f.resp : '', f.desc + valuesText(f), f.note || '']
      .filter(Boolean).join('  ')).join('\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([txt], {type: 'text/plain'}));
    a.download = 'askoheat-modbus-' + new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-') + '.txt';
    a.click();
    URL.revokeObjectURL(a.href);
  };
  $('t-body').onclick = e => {
    const tr = e.target.closest('tr[data-seq]');
    if (!tr) return;
    selected = +tr.dataset.seq;
    detail(frames.find(f => f.seq === selected));
    render();
  };
  document.addEventListener('tabshown', e => { if (e.detail === 'trace') { render(); $('t-wrap').scrollTop = $('t-wrap').scrollHeight; } });
  poll();
})();
