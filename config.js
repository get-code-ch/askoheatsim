// Onglet Configuration Home Assistant : voies de pilotage de l'ASKOHEAT+ 2.0, avantages /
// inconvénients, et générateur de package HA. Sources : table Modbus Askoma v1.16 (13.05.2024).
(() => {
  const OPTIONS = [
    {
      id: 'feedin', title: 'Modbus · registre 320 « injection » (Power to Heat)', tag: 'recommandé avec un compteur', tagCls: 'ok',
      short: 'HA transmet la mesure du compteur, l\'appareil régule seul.',
      how: `Home Assistant recopie toutes les 10 s la puissance mesurée au compteur (négative = injection) dans le registre 320
            du bloc gestionnaire d'énergie (identique au 202). L'ASKOHEAT+ choisit lui-même l'étage pour consommer le surplus. Bit 2 du registre 502.`,
      pros: [
        'Une seule automation dans HA : elle transmet la mesure, la régulation est dans l\'appareil',
        'Réagit à chaque écriture, sans boucle de régulation à mettre au point',
        'Valeur positive = soutirage : l\'appareil s\'arrête de lui-même',
        'Retour d\'état complet par la même liaison (températures, puissance, entrée active)',
        'Sécurité : sans écriture pendant 60 s, les commandes 318-320 (et 200-202) sont effacées (504 bit 0)',
      ],
      cons: [
        'Pas de réserve, de priorité ni d\'horaire côté HA : l\'appareil prend tout le surplus disponible',
        'Paliers de 500 W : jusqu\'à ~499 W de surplus restent injectés',
        'Si d\'autres charges pilotables (voiture, batterie) visent le même surplus, elles se le disputent',
        'Dépend de HA, du réseau et du compteur : panne = plus de chauffe solaire (mais arrêt sûr)',
        'Disponible depuis le firmware 4.2.1',
      ],
      regs: '320 = 202 (int16, −30000…30000 W, fonction 6) · lecture 316 état, 317 puissance, 325-334 sondes · 502 bit 2 · 504 bit 0/1 · 539 délai · 597 limite de température',
    },
    {
      id: 'setpoint', title: 'Modbus · registre 319 « consigne de puissance »', tag: 'le plus de contrôle', tagCls: 'warn',
      short: 'HA calcule la puissance à donner, avec réserve et priorités.',
      how: `Home Assistant calcule la puissance à donner au corps de chauffe (surplus − réserve) et l'écrit en W dans le registre 319
            (identique au 201). L'appareil prend l'étage inférieur ou égal à la consigne. Bit 3 du registre 502.`,
      pros: [
        'Réserve d\'injection, puissance minimale, horaires et priorités réglables dans HA',
        'Se coordonne avec les autres charges (voiture, batterie, pompe à chaleur)',
        'Même retour d\'état et même sécurité watchdog que le 320',
        'La consigne peut venir d\'autre chose que du PV (tarif, prévision météo, prix dynamique)',
      ],
      cons: [
        'La régulation (consigne = puissance actuelle − mesure au compteur − réserve) est à écrire et à maintenir dans HA',
        'Consigne minimale de 250 W (doc Askoma) ; paliers de 500 W',
        'Boucle plus lente : HA lit la puissance, calcule, puis écrit',
      ],
      regs: '319 = 201 (int16, 250…30000 W, fonction 6) · 502 bit 3 · 504 bit 0/1 · 597 limite de température',
    },
    {
      id: 'step', title: 'Modbus · registre 318 « étage »', tag: 'manuel / scénarios', tagCls: '',
      short: 'HA impose l\'étage : tests, bouton « boost », scénarios.',
      how: `Home Assistant impose directement l'étage 0 à 7 dans le registre 318 (identique au 200 ; bits 0-2 = résistances 1 à 3). Bit 4 du registre 502.`,
      pros: [
        'Contrôle total et prévisible : idéal pour les tests, un bouton « boost » ou un scénario horaire',
        'Indépendant de toute mesure de compteur',
      ],
      cons: [
        'Aucune régulation automatique sur le surplus',
        'L\'étage doit être réécrit au moins toutes les 60 s si le watchdog est actif',
        'Une entrée 0-10 V active a la priorité sur le registre 318 / 200',
      ],
      regs: '318 = 200 (bits 0-2, fonction 6) · 502 bit 4 · 596 limite de température',
    },
    {
      id: 'analog', title: 'Entrée 0-10 V (par ex. Shelly Pro Dimmer 0/1-10V)', tag: 'sans Modbus pour piloter', tagCls: '',
      short: 'Un module 0-10 V commandé par HA fournit la consigne en tension.',
      how: `Un module 0-10 V (Shelly) commandé par HA fournit une tension à l'entrée analogique de l'ASKOHEAT+.
            L'appareil traduit la tension en étage avec 8 seuils réglables (registres 556-589). Bit 5 du registre 502.
            HA règle la luminosité du Shelly comme une consigne de puissance.`,
      pros: [
        'Câblage simple et robuste, sans dépendre du protocole Modbus pour piloter',
        'Le Shelly reste pilotable seul (application, scènes) si HA est arrêté',
        'Seuils et étages réglables dans l\'appareil ; limite de température dédiée',
        'Combinable : piloter en 0-10 V et lire les températures en Modbus',
      ],
      cons: [
        'Matériel et câblage en plus (électricien), à faire valider pour l\'entrée de l\'appareil',
        'Résolution identique (7 étages) ; seuils à caler sur la sortie du Shelly',
        'Pas de watchdog réseau : si HA s\'arrête, le Shelly garde sa dernière valeur (le thermostat reste la sécurité)',
        'Pas de retour d\'état sans Modbus en plus',
        'Dans ce simulateur, l\'entrée 0-10 V est un curseur : HA ne peut pas la commander',
      ],
      regs: '502 bit 5 · seuils 556-589 · lecture 323-324 tension mesurée (float32), 316 état · 504 bit 5',
    },
  ];

  const AUTONOMOUS = [
    ['Température minimale', '502 octet haut bit 1 · 595', 'L\'appareil maintient une température plancher, même sans PV (énergie du réseau). Confort garanti, mais consommation hors surplus.'],
    ['Heures creuses', '502 octet haut bit 0 · 552-555 · 598', 'Chauffe pendant une plage horaire (tarif bas), jusqu\'à une limite de température propre.'],
    ['Anti-légionelles', '509-515 · 510', 'Montée périodique à 50-65 °C, en préférant l\'énergie injectée (509 bit 14) ou en attendant le PV des jours suivants.'],
    ['Contact « Heatpump Request » / SG-Ready', '502 bit 6 · 590-591 · 599', 'Un contact sec (onduleur, pompe à chaleur, gestionnaire d\'énergie) impose un étage. Fonctionne sans réseau.'],
    ['Bouton secours', '502 bit 7 · 592 · 503', 'Pleine puissance pendant la durée du registre 503 si la production principale est en panne.'],
    ['Limite de chauffe continue', '503 (2-10080 min) · 504 bits 4-7', 'Arrêt après N minutes de chauffe continue, par source de commande.'],
    ['Gestionnaires d\'énergie intégrés', '502 octet haut bits 2-3', 'SMA SEMP (Sunny Home Manager) et SENEC.Home : l\'appareil se pilote sans HA.'],
  ];

  const MATRIX = [
    ['Registre écrit', '320', '319', '318', 'aucun (Shelly)'],
    ['Logique dans HA', 'minimale', 'régulation', 'scénarios', 'régulation'],
    ['Réserve / priorités', 'non', 'oui', 'manuel', 'oui'],
    ['Matériel en plus', 'non', 'non', 'non', 'module 0-10 V'],
    ['Si HA s\'arrête', 'arrêt en 60 s', 'arrêt en 60 s', 'arrêt en 60 s', 'garde la dernière valeur'],
    ['Retour d\'état', 'Modbus', 'Modbus', 'Modbus', 'Modbus en option'],
    ['Simulable ici', 'oui', 'oui', 'oui', 'curseur seulement'],
  ];

  const DEFAULTS = {
    link: 'integration', prefix: 'askoheat',
    mode: 'feedin', target: 'real', host: 'askoheat.local', simhost: 'askoheatsim.askoheatsim.svc.cluster.local',
    meter: 'two', imp: 'sensor.gplug_puissance_soutiree', exp: 'sensor.gplug_puissance_injectee',
    signed: 'sensor.puissance_reseau', unit: 'W', interval: 10, watchdog: true, restart: true,
    writecfg: true, offmin: 1440, mintemp: false, mintempv: 45, hp: true, emerg: true,
    reserve: 100, minimum: 500, light: 'light.chauffe_eau', port: 502, maxpower: 3500,
    format: 'yaml', tfdest: 'none', tffile: 0,
  };
  let C = {...DEFAULTS, ...JSON.parse(localStorage.getItem('askoheat-cfg') || '{}')};
  let openedFor = null;

  function guideHtml() {
    const opt = o => `<details class="opt" id="opt-${o.id}">
      <summary><span class="t">${o.title}</span> ${o.tag ? `<span class="tag ${o.tagCls}">${o.tag}</span>` : ''}<span class="s">${o.short}</span></summary>
      <div class="body">
      <div>${o.how}</div>
      <div class="pc">
        <div><h4 class="ok">Avantages</h4><ul>${o.pros.map(p => `<li>${p}</li>`).join('')}</ul></div>
        <div><h4 class="crit">Inconvénients</h4><ul>${o.cons.map(p => `<li>${p}</li>`).join('')}</ul></div>
      </div>
      <div class="regs-line">Registres : ${o.regs}</div>
      <div style="margin-top:8px"><button data-use="${o.id}">Choisir cette voie</button></div>
      </div>
    </details>`;
    return `<section class="card">
      <h2>Piloter l'ASKOHEAT+ 2.0 depuis Home Assistant</h2>
      <p style="margin-top:0">L'appareil accepte plusieurs entrées de commande, activées bit par bit dans le registre <code>502</code>.
      Quatre voies se prêtent à Home Assistant. Elles peuvent coexister ; quand plusieurs sont actives, l'appareil applique sa propre priorité
      (la documentation précise seulement que secours et contact PAC passent avant le registre 200, et que le 0-10 V l'emporte sur le 200).
      Le générateur utilise le <b>bloc gestionnaire d'énergie 300-336</b> : état, puissance, températures et commandes au même endroit,
      les registres 318-320 étant identiques à 200-202. Cliquez une voie pour voir le détail ; celle choisie dans le générateur s'ouvre seule.</p>
      <p>Deux façons de relier Home Assistant à l'appareil, au choix dans le générateur :</p>
      <ul style="margin-top:0;padding-left:18px">
        <li><b>Intégration Askoheat+</b> (HACS, toggm/askoheat) : elle lit tous les blocs et expose chaque réglage comme entité ;
            la voie injection est intégrée (« Auto feed-in »). Le package ne contient que la régulation, et le générateur liste
            les entités à régler dans l'intégration.</li>
        <li><b>Modbus YAML</b> : le package déclare lui-même la connexion (hub « askoheat »), les capteurs et les écritures de registres.
            À n'utiliser que sans l'intégration, pour ne pas avoir deux clients et des entités en double.</li>
      </ul>
      <table class="matrix"><thead><tr><th></th><th>Injection</th><th>Consigne</th><th>Étage</th><th>0-10 V</th></tr></thead>
      <tbody>${MATRIX.map(r => `<tr><th>${r[0]}</th>${r.slice(1).map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>
    </section>
    <div style="margin-top:16px">${OPTIONS.map(opt).join('')}</div>
    <details class="opt">
      <summary><span class="t">Fonctions autonomes de l'appareil</span><span class="s">Température minimale, heures creuses, légionelles, contact PAC, secours, SMA SEMP…</span></summary>
      <div class="body">
      <p style="margin-top:0">Elles fonctionnent sans Home Assistant et se combinent avec les voies ci-dessus.</p>
      <table><thead><tr><th>Fonction</th><th>Registres</th><th>Effet</th></tr></thead>
      <tbody>${AUTONOMOUS.map(r => `<tr><td><b>${r[0]}</b></td><td><code>${r[1]}</code></td><td>${r[2]}</td></tr>`).join('')}</tbody></table>
      </div>
    </details>
    <details class="opt">
      <summary><span class="t">Bonnes pratiques Modbus</span><span class="s">Fréquence d'interrogation, watchdog, codes de fonction, bloc 300-336…</span></summary>
      <div class="body">
      <ul style="margin:0;padding-left:18px">
        <li>Bloc gestionnaire d'énergie 300-336 (fonction 4, 37 registres) : 300-315 numéro de série, 316 état, 317 puissance,
            318-320 commandes (écriture en fonction 6), 321 secours, 322 contact PAC, 323-334 tension 0-10 V et sondes 0-4 en float32.
            Une intégration peut tout lire en une seule requête ; l'intégration Modbus de HA fait une lecture par capteur.</li>
        <li>L'appareil met ses valeurs à jour chaque seconde : interroger plus vite n'apporte rien. 5-10 s suffisent.</li>
        <li>Écrire la commande toutes les 10 s : bien en dessous des 60 s du watchdog, même si une écriture échoue.</li>
        <li>Fonctions 3/6 pour 200-202 et 500-555 (holding), fonction 4 pour 100-109, 300-336, 600-698 et 700-758 (input).</li>
        <li>8 connexions simultanées au maximum. L'identifiant d'unité est ignoré.</li>
        <li>Les valeurs négatives (319/320, 201/202) s'écrivent en complément à deux : <code>valeur % 65536</code>.</li>
        <li>Pas d'authentification : gardez le port 502 dans un réseau de confiance.</li>
        <li>Non documenté, à vérifier sur l'appareil : ordre des mots des float32 (supposé mot fort en premier), priorité exacte entre entrées.</li>
      </ul>
      </div>
    </details>`;
  }

  function formHtml() {
    const opt = (v, t) => `<option value="${v}">${t}</option>`;
    return `<h2>Générateur de package Home Assistant</h2>
      <div class="row" style="margin-bottom:12px">
        <button class="primary" id="cfg-toggle">Afficher le YAML</button>
        <button data-yaml="copy">Copier</button>
        <button data-yaml="download">Télécharger</button>
        <button id="cfg-import" title="Recharger le formulaire depuis un fichier askoheat.auto.tfvars">Importer un .tfvars…</button>
        <input type="file" id="cfg-import-file" accept=".tfvars,.hcl,.txt" hidden>
      </div>
      <div id="cfg-import-result"></div>
      <div class="grid2">
        <div><label>Format</label><select data-c="format">${opt('yaml', 'package YAML')}${opt('terraform', 'Terraform (template + variables)')}</select></div>
        <div data-show="terraform"><label>Ressource Terraform</label><select data-c="tfdest">
          ${opt('none', 'aucune : local.askoheat_package')}${opt('configmap', 'ConfigMap Kubernetes')}${opt('local', 'fichier local (local_file)')}</select></div>
      </div>
      <div class="note" data-show="terraform">Le template, <code>askoheat.tf</code> et <code>askoheat_variables.tf</code> sont fixes
        (les mêmes pour toutes les installations) ; tous les réglages ci-dessous, y compris la connexion et la voie, sont des variables
        de <code>askoheat.auto.tfvars</code>. Ce fichier se réimporte ici avec « Importer un .tfvars ».</div>
      <label>Connexion à l'ASKOHEAT+</label><select data-c="link">
        ${opt('integration', 'intégration Askoheat+ (HACS, toggm/askoheat)')}${opt('modbus', 'Modbus YAML (hub « askoheat » dans le package)')}</select>
      <div data-show="integration">
        <label>Préfixe des entités de l'intégration</label><input type="text" data-c="prefix">
        <div class="note">Les entités s'appellent <code>switch.&lt;préfixe&gt;_…</code>, <code>number.&lt;préfixe&gt;_…</code> (défaut : <code>askoheat</code>).
        L'adresse de l'appareil se règle dans l'intégration.</div>
      </div>
      <div class="grid2">
        <div><label>Voie de pilotage</label><select data-c="mode">
          ${opt('feedin', '320 injection')}${opt('setpoint', '319 consigne')}${opt('step', '318 étage')}${opt('analog', '0-10 V (Shelly)')}</select></div>
        <div><label>Cible</label><select data-c="target">${opt('real', 'appareil réel')}${opt('sim', 'ce simulateur')}</select></div>
      </div>
      <div data-show="modbus">
      <label>Adresse de l'ASKOHEAT+</label><input type="text" data-c="host">
      <label>Adresse du simulateur (Modbus TCP)</label><input type="text" data-c="simhost">
      <div class="grid2"><div><label>Port Modbus TCP</label><input type="number" data-c="port" min="1" max="65535"></div></div>
      </div>
      <div data-show="meter">
        <label>Mesure au compteur</label><select data-c="meter">${opt('two', 'deux capteurs : soutirage et injection')}${opt('one', 'un capteur signé (+ soutirage, − injection)')}</select>
        <div class="grid2" data-show="two">
          <div><label>Capteur soutirage</label><input type="text" data-c="imp"></div>
          <div><label>Capteur injection</label><input type="text" data-c="exp"></div>
        </div>
        <div data-show="one"><label>Capteur signé</label><input type="text" data-c="signed"></div>
        <div class="grid2">
          <div><label>Unité des capteurs</label><select data-c="unit">${opt('W', 'W')}${opt('kW', 'kW')}</select></div>
          <div><label>Écriture toutes les (s)</label><input type="number" data-c="interval" min="1" max="300"></div>
        </div>
      </div>
      <div class="grid2" data-show="reg">
        <div><label>Réserve d'injection (W)</label><input type="number" data-c="reserve" min="0" max="2000" step="50"></div>
        <div><label>Puissance minimale (W)</label><input type="number" data-c="minimum" min="500" max="30000" step="500"></div>
      </div>
      <div class="grid2"><div><label>Puissance du corps de chauffe (W)</label><input type="number" data-c="maxpower" min="500" max="30000" step="500"></div></div>
      <div data-show="analog"><label>Entité du module 0-10 V</label><input type="text" data-c="light"></div>
      <label class="check" data-show="modbus"><input type="checkbox" data-c="writecfg"> Écrire la configuration (502, 503, 504, 595) au démarrage de HA</label>
      <div data-show="cfgopts">
        <div class="note" data-show="integration" style="margin-top:8px">Réglages de l'appareil (listés plus bas avec leurs entités) :</div>
        <label class="check"><input type="checkbox" data-c="watchdog"> 504 bit 0 · arrêt après 60 s sans écriture</label>
        <label class="check"><input type="checkbox" data-c="restart"> 504 bit 1 · reprise automatique après une coupure</label>
        <label class="check"><input type="checkbox" data-c="hp"> 502 bit 6 · contact PAC autorisé</label>
        <label class="check"><input type="checkbox" data-c="emerg"> 502 bit 7 · bouton secours autorisé</label>
        <label class="check"><input type="checkbox" data-c="mintemp"> Température minimale (502 bit 9, reg. 595)</label>
        <div class="grid2">
          <div data-show="mintemp"><label>Température minimale (°C)</label><input type="number" data-c="mintempv" min="0" max="95"></div>
          <div><label>Arrêt après chauffe continue (min, 503)</label><input type="number" data-c="offmin" min="2" max="10080"></div>
        </div>
      </div>
      <div id="cfg-warn"></div>
      <div id="cfg-regs" class="note"></div>
      <div class="row" style="margin-top:10px"><button id="cfg-reset">Valeurs par défaut</button></div>`;
  }

  // ---------------------------------------------------------------- génération
  // Une seule source : le template Terraform terraform/packages/askoheat.yaml.tftpl, servi par le simulateur.
  // Le YAML est rendu ici par un interpréteur du langage de template de Terraform (sous-ensemble utilisé :
  // ${expr}, %{ if }/%{ else }/%{ endif }, marqueurs ~) ; le format Terraform livre les mêmes fichiers et un
  // askoheat.auto.tfvars. Terraform et le navigateur produisent donc exactement le même package.
  const SRC = {tpl: null, main: null, vars: null};
  const SRC_FILES = {tpl: 'terraform/packages/askoheat.yaml.tftpl', main: 'terraform/askoheat.tf', vars: 'terraform/askoheat_variables.tf'};

  function registers() {
    let r502 = 0;
    if (C.mode === 'feedin') r502 |= 1 << 2;
    if (C.mode === 'setpoint') r502 |= 1 << 3;
    if (C.mode === 'step') r502 |= 1 << 4;
    if (C.mode === 'analog') r502 |= 1 << 5;
    if (C.hp) r502 |= 1 << 6;
    if (C.emerg) r502 |= 1 << 7;
    if (C.mintemp) r502 |= 1 << 9;
    const r504 = (C.watchdog ? 1 : 0) | (C.watchdog && C.restart ? 2 : 0);
    return {r502, r504};
  }

  // ---- Variables Terraform (askoheat_<nom>) <-> formulaire : [nom, clé de C, vers tfvars, depuis tfvars, groupe]
  const str = k => [v => String(v), x => String(x)];
  const num = k => [v => +v, x => +x];
  const bool = k => [v => !!v, x => x === true];
  const TFMAP = [
    ['link', 'link', ...str(), 'Pilotage'],
    ['mode', 'mode', ...str(), 'Pilotage'],
    ['target_simulator', 'target', v => v === 'sim', x => x === true ? 'sim' : 'real', 'Pilotage'],
    ['host', 'host', ...str(), 'Connexion'],
    ['simulator_host', 'simhost', ...str(), 'Connexion'],
    ['port', 'port', ...num(), 'Connexion'],
    ['entity_prefix', 'prefix', v => String(v || 'askoheat').trim(), x => String(x), 'Connexion'],
    ['meter', 'meter', ...str(), 'Mesure au compteur'],
    ['meter_unit', 'unit', ...str(), 'Mesure au compteur'],
    ['grid_import_entity', 'imp', ...str(), 'Mesure au compteur'],
    ['grid_export_entity', 'exp', ...str(), 'Mesure au compteur'],
    ['grid_entity', 'signed', ...str(), 'Mesure au compteur'],
    ['write_interval', 'interval', ...num(), 'Régulation'],
    ['reserve', 'reserve', ...num(), 'Régulation'],
    ['minimum', 'minimum', ...num(), 'Régulation'],
    ['heater_max_power', 'maxpower', ...num(), 'Régulation'],
    ['light_entity', 'light', ...str(), 'Régulation'],
    ['write_config', 'writecfg', ...bool(), 'Configuration de l\'appareil'],
    ['watchdog', 'watchdog', ...bool(), 'Configuration de l\'appareil'],
    ['auto_restart', 'restart', ...bool(), 'Configuration de l\'appareil'],
    ['heatpump_input', 'hp', ...bool(), 'Configuration de l\'appareil'],
    ['emergency_input', 'emerg', ...bool(), 'Configuration de l\'appareil'],
    ['min_temp_enabled', 'mintemp', ...bool(), 'Configuration de l\'appareil'],
    ['min_temp', 'mintempv', ...num(), 'Configuration de l\'appareil'],
    ['auto_off_minutes', 'offmin', ...num(), 'Configuration de l\'appareil'],
  ];
  const tfVars = () => Object.fromEntries(TFMAP.map(([n, k, to]) => [n, to(C[k])]));

  // Valeurs passées au template : mêmes calculs que terraform/askoheat.tf
  function tplVars(v) {
    return {...v,
      host: v.target_simulator ? v.simulator_host : v.host,
      grid_sensor: v.meter === 'one' && v.meter_unit === 'W' ? v.grid_entity : 'sensor.askoheat_reseau',
      load_sensor: v.link === 'modbus' ? 'sensor.askoheat_puissance' : `sensor.${v.entity_prefix}_heater_load`,
    };
  }

  // ---- Interpréteur du langage de template de Terraform (sous-ensemble)
  function tfExpr(src, vars) {
    const toks = [];
    const re = /\s*(?:("(?:[^"\\]|\\.)*")|(\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(==|!=|&&|\|\||<=|>=|[!?:()+\-*/%<>,]))/y;
    let m;
    while (re.lastIndex < src.length && (m = re.exec(src))) {
      if (m[1] !== undefined) toks.push({s: JSON.parse(m[1])});
      else if (m[2] !== undefined) toks.push({n: +m[2]});
      else if (m[3] !== undefined) toks.push({id: m[3]});
      else toks.push({op: m[4]});
    }
    if (src.slice(re.lastIndex).trim()) throw new Error(`expression illisible : ${src}`);
    let p = 0;
    const peek = o => toks[p] && toks[p].op === o;
    const eat = o => { if (!peek(o)) throw new Error(`« ${o} » attendu dans : ${src}`); p++; };
    const BIN = [['||'], ['&&'], ['==', '!='], ['<', '>', '<=', '>='], ['+', '-'], ['*', '/', '%']];
    const apply = (o, a, b) => ({'||': a || b, '&&': a && b, '==': a === b, '!=': a !== b, '<': a < b, '>': a > b, '<=': a <= b,
                                 '>=': a >= b, '+': a + b, '-': a - b, '*': a * b, '/': a / b, '%': a % b})[o];
    function cond() {
      const c = bin(0);
      if (!peek('?')) return c;
      p++; const a = cond(); eat(':'); const b = cond();
      return c ? a : b;
    }
    function bin(level) {
      if (level === BIN.length) return unary();
      let a = bin(level + 1);
      while (toks[p] && BIN[level].includes(toks[p].op)) { const o = toks[p++].op; a = apply(o, a, bin(level + 1)); }
      return a;
    }
    function unary() {
      if (peek('!')) { p++; return !unary(); }
      if (peek('-')) { p++; return -unary(); }
      return primary();
    }
    function primary() {
      const t = toks[p++];
      if (!t) throw new Error(`expression incomplète : ${src}`);
      if (t.s !== undefined) return t.s;
      if (t.n !== undefined) return t.n;
      if (t.op === '(') { const v = cond(); eat(')'); return v; }
      if (t.id === 'true') return true;
      if (t.id === 'false') return false;
      if (t.id && peek('(')) {
        p++; const args = [];
        while (!peek(')')) { args.push(cond()); if (peek(',')) p++; }
        p++;
        if (t.id === 'jsonencode') return JSON.stringify(args[0]);
        throw new Error(`fonction non prise en charge : ${t.id}`);
      }
      if (t.id) { if (!(t.id in vars)) throw new Error(`variable inconnue : ${t.id}`); return vars[t.id]; }
      throw new Error(`symbole inattendu dans : ${src}`);
    }
    const v = cond();
    if (p !== toks.length) throw new Error(`fin inattendue : ${src}`);
    return v;
  }

  function tfRender(src, vars) {
    // 1. découpage : texte, ${…} et %{…} avec leurs marqueurs ~
    const toks = [];
    let buf = '', i = 0;
    while (i < src.length) {
      if (src.startsWith('$${', i) || src.startsWith('%%{', i)) { buf += src[i] + '{'; i += 3; continue; }
      if ((src[i] === '$' || src[i] === '%') && src[i + 1] === '{') {
        let j = i + 2, ls = false;
        if (src[j] === '~') { ls = true; j++; }
        let k = j, quoted = false;
        for (; k < src.length; k++) {
          const c = src[k];
          if (quoted) { if (c === '\\') k++; else if (c === '"') quoted = false; } else if (c === '"') quoted = true; else if (c === '}') break;
        }
        let body = src.slice(j, k), rs = false;
        if (body.endsWith('~')) { rs = true; body = body.slice(0, -1); }
        toks.push({text: buf}, {kind: src[i], body: body.trim(), ls, rs});
        buf = ''; i = k + 1; continue;
      }
      buf += src[i++];
    }
    toks.push({text: buf});
    // 2. marqueurs ~ : à droite, espaces et un retour à la ligne (comme Terraform) ; à gauche, les espaces
    toks.forEach((t, n) => {
      if (t.text !== undefined) return;
      if (t.ls) toks[n - 1].text = toks[n - 1].text.replace(/[ \t]*\r?\n?[ \t]*$/, '');
      if (t.rs) toks[n + 1].text = toks[n + 1].text.replace(/^[ \t]*\r?\n?/, '');
    });
    // 3. arbre if / else / endif, puis rendu
    let p = 0;
    function seq(stops) {
      const items = [];
      while (p < toks.length) {
        const t = toks[p];
        if (t.kind === '%') {
          const kw = t.body.split(/[\s(!]/)[0];
          if (stops.includes(kw)) return items;
          if (kw !== 'if') throw new Error(`directive non prise en charge : ${t.body}`);
          p++;
          const node = {cond: t.body.slice(2), yes: seq(['else', 'endif']), no: []};
          if (toks[p] && toks[p].body === 'else') { p++; node.no = seq(['endif']); }
          if (!toks[p] || toks[p].body !== 'endif') throw new Error(`endif manquant pour : ${t.body}`);
          p++; items.push(node); continue;
        }
        items.push(t); p++;
      }
      if (stops.length) throw new Error('template incomplet');
      return items;
    }
    const out = items => items.map(t => t.cond !== undefined ? out(tfExpr(t.cond, vars) ? t.yes : t.no)
      : t.text !== undefined ? t.text : String(tfExpr(t.body, vars))).join('');
    return out(seq([]));
  }

  function yaml() {
    if (!SRC.tpl) return '# chargement du template…\n';
    return tfRender(SRC.tpl, tplVars(tfVars()));
  }

  // ---- askoheat.auto.tfvars : écriture et lecture
  const hcl = x => typeof x === 'string' ? JSON.stringify(x).replace(/\$\{/g, '$$$${').replace(/%\{/g, '%%{') : String(x);
  const pad = rows => { const w = Math.max(...rows.map(r => r[0].length)); return rows.map(([k, x]) => `${k.padEnd(w)} = ${x}`); };

  function tfvarsText() {
    const v = tfVars();
    const L = ['# ASKOHEAT+ 2.0 : réglages du package Home Assistant (seul fichier à modifier, puis terraform apply).',
               '# Se réimporte dans le générateur du simulateur askoheatsim (onglet Configuration Home Assistant).'];
    let group = null, rows = [];
    const flush = () => { if (rows.length) L.push(...pad(rows)); rows = []; };
    TFMAP.forEach(([n, , , , g]) => {
      if (g !== group) { flush(); L.push('', `# ${g}`); group = g; }
      rows.push([`askoheat_${n}`, hcl(v[n])]);
    });
    flush();
    const d = DEST[C.tfdest];
    if (d && d.vars.length) { L.push('', '# Ressource (askoheat_output.tf)'); L.push(...pad(d.vars.map(([n, , val]) => [`askoheat_${n}`, hcl(val)]))); }
    return L.join('\n') + '\n';
  }

  // Lit un fichier .tfvars (chaînes, nombres, booléens) et met à jour le formulaire
  function importTfvars(text) {
    const found = {}, unknown = [], errors = [];
    text.split(/\r?\n/).forEach((line, n) => {
      const m = line.match(/^\s*([A-Za-z0-9_]+)\s*=\s*(.*)$/);
      if (!m) { if (line.trim() && !/^\s*(#|\/\/)/.test(line)) errors.push(`ligne ${n + 1} ignorée`); return; }
      let raw = m[2].trim(), val;
      const s = raw.match(/^"((?:[^"\\]|\\.)*)"/);
      if (s) val = JSON.parse(`"${s[1]}"`).replace(/\$\$\{/g, '${').replace(/%%\{/g, '%{');
      else {
        raw = raw.replace(/\s*(#|\/\/).*$/, '');
        if (raw === 'true' || raw === 'false') val = raw === 'true';
        else if (/^-?\d+(\.\d+)?$/.test(raw)) val = +raw;
        else { errors.push(`${m[1]} : valeur non reconnue (${raw})`); return; }
      }
      found[m[1].replace(/^askoheat_/, '')] = val;
    });
    const seen = new Set(Object.keys(found));
    let count = 0;
    TFMAP.forEach(([n, k, , from]) => { if (n in found) { C[k] = from(found[n]); count++; delete found[n]; } });
    Object.entries(DEST).forEach(([id, d]) => d.vars.forEach(([n]) => { if (n in found) { C.tfdest = id; delete found[n]; } }));
    unknown.push(...Object.keys(found));
    const missing = TFMAP.filter(([n]) => !seen.has(n)).map(([n]) => n);
    return {count, unknown, errors, missing};
  }

  // ---- Fichiers du format Terraform
  // Ressource facultative qui reçoit local.askoheat_package (vars : [nom, description, valeur par défaut])
  const DEST = {
    none: {vars: [], tf: null},
    configmap: {
      vars: [['configmap_name', 'ConfigMap qui contient le package (montée sur /config/packages)', 'homeassistant-askoheat'],
             ['namespace', 'Namespace de Home Assistant', 'homeassistant']],
      tf: ['# À monter dans le pod de HA sur /config/packages (homeassistant: packages: !include_dir_named packages).',
           'resource "kubernetes_config_map_v1" "askoheat_package" {',
           '  metadata {', '    name      = var.askoheat_configmap_name', '    namespace = var.askoheat_namespace', '  }',
           '  data = {', '    "askoheat.yaml" = local.askoheat_package', '  }', '}'],
    },
    local: {
      vars: [['package_path', 'Fichier du package à écrire (dossier packages de HA)', 'config/packages/askoheat.yaml']],
      tf: ['# Fournisseur hashicorp/local : le fichier doit arriver dans le dossier packages de HA.',
           'resource "local_file" "askoheat_package" {', '  filename = var.askoheat_package_path', '  content  = local.askoheat_package', '}'],
    },
  };
  function outputTf() {
    const d = DEST[C.tfdest];
    const L = ['# ASKOHEAT+ 2.0 : ressource qui reçoit le package rendu par askoheat.tf', ''];
    d.vars.forEach(([n, desc, val]) => L.push(`variable "askoheat_${n}" {`, `  description = ${hcl(desc)}`, '  type        = string',
                                               `  default     = ${hcl(val)}`, '}', ''));
    return L.concat(d.tf).join('\n') + '\n';
  }

  function outputFiles() {
    if (C.format !== 'terraform') return [{name: 'askoheat.yaml', text: yaml()}];
    const files = [
      {name: 'askoheat.auto.tfvars', text: tfvarsText()},
      {name: 'askoheat.tf', text: SRC.main || ''},
      {name: 'askoheat_variables.tf', text: SRC.vars || ''},
      {name: 'packages/askoheat.yaml.tftpl', text: SRC.tpl || ''},
    ];
    if (DEST[C.tfdest] && DEST[C.tfdest].tf) files.push({name: 'askoheat_output.tf', text: outputTf()});
    return files;
  }

  // ================================================ cible : intégration Askoheat+ (HACS)
  // Entités créées par l'intégration toggm/askoheat : <domaine>.<préfixe>_<clé>.
  const E = (dom, key) => `${dom}.${(C.prefix || 'askoheat').trim()}_${key}`;
  // entités désactivées par défaut dans l'intégration (à activer avant usage)
  const OFF_BY_DEFAULT = new Set(['load_setpoint', 'load_setpoint_value_enabled', 'auto_off_modbus_timeout_enabled',
                                  'restart_if_em_connection_lost']);

  // Réglages à faire dans l'intégration (affichage) : [entité, valeur, remarque, désactivée par défaut]
  function checklist() {
    const rows = [];
    // une entité désactivée par défaut n'est à activer que si on s'en sert (valeur « on »)
    const sw = (key, on, note = '') => rows.push([E('switch', key), on ? 'on' : 'off', note, on && OFF_BY_DEFAULT.has(key)]);
    const nb = (key, v, note = '') => rows.push([E('number', key), String(v), note, OFF_BY_DEFAULT.has(key)]);
    sw('load_feedin_value_enabled', C.mode === 'feedin', 'Load feed-in mode (502 bit 2)');
    sw('load_setpoint_value_enabled', C.mode === 'setpoint', 'Load set-point mode (502 bit 3)');
    sw('set_heater_step_value_enabled', C.mode === 'step', 'Set heater step mode (502 bit 4)');
    sw('analog_input_enabled', C.mode === 'analog', '0-10 V (502 bit 5) – unité « Analog input control » à cocher dans les options');
    sw('auto_feedin', C.mode === 'feedin', C.mode === 'feedin' ? 'Auto feed-in : l\'intégration écrit elle-même le 320' : 'Auto feed-in : n\'écrit plus le 320');
    if (C.mode === 'feedin') nb('auto_feedin_buffer', C.reserve, 'réserve d\'injection (W)');
    if (C.mode === 'setpoint') rows.push([E('number', 'load_setpoint'), '(écrit par le package)', 'consigne 319', true]);
    sw('auto_off_modbus_timeout_enabled', C.watchdog, 'arrêt après 60 s sans écriture (504 bit 0)');
    sw('restart_if_em_connection_lost', C.watchdog && C.restart, 'reprise automatique (504 bit 1)');
    sw('heatpump_request_enabled', C.hp, 'contact PAC (502 bit 6) – unité « Heatpump control » à cocher dans les options');
    sw('emergency_mode_enabled', C.emerg, 'bouton secours (502 bit 7)');
    sw('hold_minimal_temperature_enabled', C.mintemp, 'température minimale (502 bit 9)');
    nb('minimal_temperature', C.mintempv, '°C (595)');
    nb('auto_heater_off_minutes', C.offmin, 'arrêt après N min de chauffe continue (503)');
    return rows;
  }

  // L'auto-feed-in attend un seul capteur signé en W ; sinon le package crée sensor.askoheat_reseau.
  function needGridTemplate() { return !(C.meter === 'one' && C.unit === 'W'); }
  function gridEntity() { return needGridTemplate() ? 'sensor.askoheat_reseau' : C.signed; }

  // Archive zip sans compression (plusieurs fichiers en un téléchargement)
  const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
  const crc32 = b => { let c = 0xFFFFFFFF; for (const x of b) c = CRC[(c ^ x) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; };
  function zip(files) {
    const enc = new TextEncoder(), parts = [], central = [];
    let off = 0;
    const d = new Date();
    const time = (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1);
    const day = ((d.getFullYear() - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate();
    for (const f of files) {
      const name = enc.encode(f.name), data = enc.encode(f.text), crc = crc32(data);
      const h = (sig, extra) => { const b = new DataView(new ArrayBuffer(extra)); b.setUint32(0, sig, true); return b; };
      const loc = h(0x04034b50, 30);
      [[4, 20], [6, 0x0800], [8, 0], [10, time], [12, day], [26, name.length], [28, 0]].forEach(([o, v]) => loc.setUint16(o, v, true));
      [[14, crc], [18, data.length], [22, data.length]].forEach(([o, v]) => loc.setUint32(o, v, true));
      const cen = h(0x02014b50, 46);
      [[4, 20], [6, 20], [8, 0x0800], [10, 0], [12, time], [14, day], [28, name.length], [30, 0], [32, 0], [34, 0], [36, 0]].forEach(([o, v]) => cen.setUint16(o, v, true));
      [[16, crc], [20, data.length], [24, data.length], [38, 0], [42, off]].forEach(([o, v]) => cen.setUint32(o, v, true));
      parts.push(loc, name, data);
      central.push(cen, name);
      off += 30 + name.length + data.length;
    }
    const size = central.reduce((s, b) => s + b.byteLength, 0);
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true);
    end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
    end.setUint32(12, size, true); end.setUint32(16, off, true);
    return new Blob([...parts, ...central, end], {type: 'application/zip'});
  }

  function checklistHtml() {
    const rows = checklist().map(([e, v, n, off]) =>
      `<tr><td><code>${e}</code>${off ? ' <span class="warn" title="désactivée par défaut dans l\'intégration">· à activer</span>' : ''}</td><td><b>${v}</b></td><td class="muted">${n}</td></tr>`).join('');
    const extra = C.mode === 'feedin'
      ? `<tr><td>Options de l'intégration (Reconfigurer)</td><td><b><code>${gridEntity()}</code></b></td><td class="muted">capteur de puissance, « inverser » décoché</td></tr>` : '';
    return `<b>Réglages dans l'intégration Askoheat+</b>
      <table style="margin-top:4px"><thead><tr><th>Entité</th><th>Valeur</th><th></th></tr></thead><tbody>${rows}${extra}</tbody></table>`;
  }

  function warnings() {
    const w = [];
    const {r502, r504} = registers();
    if (C.mode !== 'step' && C.mode !== 'analog' && C.watchdog && C.interval >= 60)
      w.push('crit', `Écriture toutes les ${C.interval} s avec le watchdog de 60 s : les commandes seront effacées entre deux écritures. Restez à 10-20 s.`);
    if (C.mode !== 'analog' && !C.watchdog)
      w.push('warn', 'Sans watchdog (504 bit 0), la dernière commande reste active si HA s\'arrête. Le thermostat reste la seule limite.');
    if (C.interval < 2) w.push('warn', 'L\'appareil met ses valeurs à jour chaque seconde ; écrire plus vite charge le réseau sans gain.');
    if (C.link === 'integration') {
      if (C.mode === 'feedin')
        w.push('ok', `Voie 320 avec l'intégration : son « Auto feed-in » écrit la mesure toutes les 10 s. Le package ${needGridTemplate() ? 'ne fournit que le capteur <code>sensor.askoheat_reseau</code> (W, signé) à choisir dans ses options' : 'est vide : votre capteur convient tel quel'}.`);
      if (C.target === 'sim' && C.mode === 'feedin')
        w.push('ok', 'Simulateur : mode « Piloté par HA ». Il ajoute lui-même sa charge à la mesure : donnez à l\'intégration la mesure brute du compteur, sans y ajouter la puissance des résistances.');
      if (C.target === 'sim' && C.mode === 'setpoint')
        w.push('ok', 'Simulateur : en mode consigne il ne compense pas ; le package ajoute la puissance simulée (heater load) à la mesure. Avec l\'appareil réel, choisissez la cible « appareil réel ».');
      if (C.mode === 'analog' && C.target === 'sim')
        w.push('warn', 'Le simulateur n\'a pas de Shelly : son entrée 0-10 V se règle avec le curseur. Le package sert à tester la logique avec le vrai module.');
      if (C.hp || C.mode === 'analog')
        w.push('warn', 'Les entités 0-10 V et contact PAC n\'existent que si les unités « Analog input control » / « Heatpump control » sont cochées dans les options de l\'intégration.');
    }
    if (C.link === 'modbus' && C.target === 'sim' && C.mode === 'feedin')
      w.push('ok', 'Simulateur + vrai compteur : mettez le simulateur en mode « Piloté par HA » (onglet Simulation). En mode autonome, son port Modbus est fermé et ces entités sont indisponibles.');
    if (C.link === 'modbus' && C.target === 'sim' && C.mode === 'setpoint')
      w.push('ok', 'Simulateur + vrai compteur : le package ajoute la puissance simulée à la mesure (le compteur ne la voit pas). Retirez cet ajout pour l\'appareil réel en choisissant la cible « appareil réel ».');
    if (C.link === 'modbus' && C.target === 'sim' && C.mode === 'analog')
      w.push('warn', 'Le simulateur n\'a pas de Shelly : son entrée 0-10 V se règle avec le curseur de l\'onglet Simulation. Le package sert ici à tester la logique avec le vrai module.');
    if (C.mintemp) w.push('warn', `Température minimale à ${C.mintempv} °C : l'appareil chauffe aussi sur le réseau (la nuit, en hiver) pour la maintenir.`);
    if (C.link === 'modbus' && C.writecfg && C.target === 'real')
      w.push('warn', 'Écrire 502/504 modifie la configuration de l\'appareil réel. Notez d\'abord les valeurs actuelles (page /expert ou /getall de l\'ASKOHEAT+). Vérifiez aussi que le firmware connaît la voie choisie (320 / 202 : 4.2.1 ou plus).');
    if (C.mode === 'analog')
      w.push('warn', 'Faites correspondre les seuils de l\'entrée 0-10 V (registres 556-589) à la sortie du module : par exemple 1,4 V par étage pour 0-10 V = 0-3,5 kW.');
    let html = '';
    for (let i = 0; i < w.length; i += 2) html += `<div class="warnbox" style="border-color:var(--${w[i] === 'ok' ? 'series-1' : w[i]})">${w[i + 1]}</div>`;
    $('cfg-warn').innerHTML = html;
    $('cfg-regs').innerHTML = C.link === 'integration' ? checklistHtml() : C.writecfg
      ? `Configuration écrite au démarrage : <code>502 = ${r502} (0b${r502.toString(2).padStart(10, '0')})</code> · <code>503 = ${C.offmin}</code> · <code>504 = ${r504} (0b${r504.toString(2).padStart(2, '0')})</code>${C.mintemp ? ` · <code>595 = ${C.mintempv}</code>` : ''}`
      : '';
  }

  function sync() {
    const form = $('cfg-form');
    form.querySelectorAll('[data-c]').forEach(el => {
      const v = C[el.dataset.c];
      if (el.type === 'checkbox') el.checked = !!v; else if (document.activeElement !== el) el.value = v;
    });
    const show = {
      meter: C.mode !== 'step', two: C.meter === 'two', one: C.meter === 'one',
      reg: C.mode === 'setpoint' || C.mode === 'analog' || (C.link === 'integration' && C.mode === 'feedin'), analog: C.mode === 'analog',
      writecfg: C.writecfg, mintemp: C.mintemp,
      integration: C.link === 'integration', modbus: C.link === 'modbus', terraform: C.format === 'terraform',
      cfgopts: C.link === 'integration' || C.writecfg,
    };
    form.querySelectorAll('[data-show]').forEach(el => el.hidden = !show[el.dataset.show]);
    form.querySelector('[data-c="host"]').previousElementSibling.hidden = form.querySelector('[data-c="host"]').hidden = C.target !== 'real';
    form.querySelector('[data-c="simhost"]').previousElementSibling.hidden = form.querySelector('[data-c="simhost"]').hidden = C.target !== 'sim';
    // en mode intégration + injection, seule la réserve compte (« Auto feed-in buffer » de l'intégration)
    form.querySelector('[data-c="minimum"]').closest('div').hidden = C.link === 'integration' && C.mode === 'feedin';
    if (C.mode !== openedFor) {                      // la voie choisie s'ouvre, les autres se ferment
      OPTIONS.forEach(o => { const el = $('opt-' + o.id); el.open = o.id === C.mode; el.classList.toggle('chosen', o.id === C.mode); });
      openedFor = C.mode;
    }
    $('tab-config').classList.toggle('noyaml', !!C.hideYaml);
    const what = C.format === 'terraform' ? 'les fichiers' : 'le YAML';
    $('cfg-toggle').textContent = (C.hideYaml ? 'Afficher ' : 'Masquer ') + what;
    $('cfg-toggle').classList.toggle('primary', !!C.hideYaml);
    const files = outputFiles();
    if (!(C.tffile < files.length)) C.tffile = 0;
    $('cfg-files').innerHTML = files.length === 1 ? `<h2 style="margin:0">${files[0].name}</h2>`
      : files.map((f, i) => `<button class="${i === C.tffile ? 'sel' : 'ghost'}" data-file="${i}">${f.name}</button>`).join('');
    $('cfg-yaml').textContent = files[files.length === 1 ? 0 : C.tffile].text;
    $('cfg-note').innerHTML = C.format === 'terraform'
      ? `Placez ces fichiers dans votre module Terraform (le template dans <code>packages/</code>). <b>Seul <code>askoheat.auto.tfvars</code>
         se modifie ensuite</b> : connexion, voie, adresse, capteurs, réserve, température minimale…, puis <code>terraform apply</code>
         et un redémarrage de HA (un nouveau hub Modbus ne se charge pas à chaud). Sans ressource choisie, utilisez
         <code>local.askoheat_package</code> dans votre ConfigMap de packages. Télécharger fournit tous les fichiers dans une archive zip.`
      : `À placer dans <code>config/packages/askoheat.yaml</code>, avec <code>homeassistant: packages: !include_dir_named packages</code> dans <code>configuration.yaml</code>.
         Vérifiez dans Outils de développement → YAML, puis redémarrez HA (l'intégration Modbus ne se recharge pas à chaud).`;
    warnings();
    localStorage.setItem('askoheat-cfg', JSON.stringify(C));
  }

  $('cfg-guide').innerHTML = guideHtml();
  $('cfg-form').innerHTML = formHtml();
  $('cfg-form').addEventListener('input', e => {
    const el = e.target.closest('[data-c]');
    if (!el) return;
    const k = el.dataset.c;
    C[k] = el.type === 'checkbox' ? el.checked : el.type === 'number' ? Math.max(+el.min || 0, Math.min(+el.max || 1e9, +el.value || 0)) : el.value.trim();
    sync();
  });
  $('cfg-guide').addEventListener('click', e => {
    const b = e.target.closest('[data-use]');
    if (!b) return;
    C.mode = b.dataset.use; sync();
  });
  $('cfg-reset').onclick = () => { C = {...DEFAULTS, hideYaml: C.hideYaml}; sync(); };
  $('cfg-hide').onclick = () => { C.hideYaml = true; sync(); };
  $('cfg-toggle').onclick = () => { C.hideYaml = !C.hideYaml; sync(); };
  // Copier / Télécharger : boutons du formulaire et de la colonne YAML
  async function copyYaml(btn) {
    const label = btn.textContent;
    try { await navigator.clipboard.writeText($('cfg-yaml').textContent); btn.textContent = 'Copié ✓'; }
    catch (e) {
      if (C.hideYaml) { C.hideYaml = false; sync(); }
      const r = document.createRange(); r.selectNodeContents($('cfg-yaml')); getSelection().removeAllRanges(); getSelection().addRange(r);
      btn.textContent = 'Sélectionné : Ctrl+C';
    }
    setTimeout(() => btn.textContent = label, 2000);
  }
  function downloadYaml() {
    const files = outputFiles();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(files.length > 1 ? zip(files) : new Blob([files[0].text], {type: 'text/yaml'}));
    a.download = files.length > 1 ? 'askoheat-terraform.zip' : files[0].name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  // Import d'un askoheat.auto.tfvars
  $('cfg-import').onclick = () => $('cfg-import-file').click();
  $('cfg-import-file').onchange = async e => {
    const f = e.target.files[0];
    if (!f) return;
    const r = importTfvars(await f.text());
    e.target.value = '';
    const msg = [`<b>${f.name}</b> : ${r.count} variable${r.count > 1 ? 's' : ''} importée${r.count > 1 ? 's' : ''}.`];
    if (r.missing.length) msg.push(`Absentes (valeurs actuelles conservées) : ${r.missing.map(n => `<code>askoheat_${n}</code>`).join(', ')}.`);
    if (r.unknown.length) msg.push(`Ignorées : ${r.unknown.map(n => `<code>${n}</code>`).join(', ')}.`);
    if (r.errors.length) msg.push(r.errors.join(' · '));
    $('cfg-import-result').innerHTML = `<div class="warnbox" style="border-color:var(--${r.count && !r.errors.length ? 'series-1' : 'warn'})">${msg.join('<br>')}</div>`;
    sync();
  };
  $('cfg-files').addEventListener('click', e => {
    const b = e.target.closest('[data-file]');
    if (b) { C.tffile = +b.dataset.file; sync(); }
  });
  document.querySelectorAll('[data-yaml]').forEach(b => b.onclick = () => b.dataset.yaml === 'copy' ? copyYaml(b) : downloadYaml());
  sync();
  // Template et fichiers Terraform servis par le simulateur (même contenu que le dossier terraform/ du dépôt)
  Promise.all(Object.entries(SRC_FILES).map(([k, f]) => fetch(f).then(r => { if (!r.ok) throw new Error(f); return r.text(); }).then(t => SRC[k] = t)))
    .then(sync)
    .catch(e => { $('cfg-yaml').textContent = `# Impossible de charger ${e.message}`; });
})();
