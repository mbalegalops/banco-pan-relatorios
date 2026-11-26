(() => {
  'use strict';

  const STATUS_LABEL = { running: 'Em execução', success: 'Concluída', error: 'Erro', cancelled: 'Cancelada' };
  const STATUS_CAT = { running: 'azul', success: 'verde', error: 'vermelho', cancelled: 'ambar' };
  const DIAS = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo'];

  const ICONS = {
    back: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="19" y1="12" x2="5" y2="12"></line><polyline points="12 19 5 12 12 5"></polyline></svg>',
    chevron: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"></polyline></svg>',
    play: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="none"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>',
    refresh: '<svg width="12.5" height="12.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"></polyline><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"></path></svg>',
    download: '<svg width="12.5" height="12.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v13"></path><path d="M6 11l6 6 6-6"></path><path d="M4 21h16"></path></svg>',
    close: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>',
    inbox: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"></polyline><path d="M5.45 5.11L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"></path></svg>',
    list: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="8" y1="6" x2="21" y2="6"></line><line x1="8" y1="12" x2="21" y2="12"></line><line x1="8" y1="18" x2="21" y2="18"></line><line x1="3" y1="6" x2="3.01" y2="6"></line><line x1="3" y1="12" x2="3.01" y2="12"></line><line x1="3" y1="18" x2="3.01" y2="18"></line></svg>',
    clock: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"></circle><polyline points="12 7 12 12 15 14"></polyline></svg>',
    key: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.5" cy="15.5" r="4.5"></circle><line x1="10.85" y1="12.15" x2="19" y2="4"></line><line x1="16" y1="7" x2="19" y2="10"></line><line x1="18" y1="5" x2="21" y2="8"></line></svg>',
    eye: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"></path><circle cx="12" cy="12" r="3"></circle></svg>',
    eyeOff: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 19c-7 0-11-7-11-7a18.5 18.5 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 7 11 7a18.5 18.5 0 0 1-2.16 3.19"></path><line x1="1" y1="1" x2="23" y2="23"></line></svg>',
  };

  const state = {
    execucoes: [],
    screen: 'index',        // 'index' | 'detail'
    selectedId: null,       // execução aberta na tela de detalhes
    screenKey: null,        // identifica a tela montada ('index' ou 'detail:<id>')
    liveId: null,
    running: false,
    schedule: null,
    warnConfig: false,
    toastTimer: null,
    // Log exibido na tela de detalhes: `live` = lido do servidor por
    // polling incremental (offset); senão, carregado inteiro do S3.
    log: { runId: null, offset: 0, live: false },
  };

  // ------------------------------------------------------------- shell

  const ROOT = document.getElementById('app');

  ROOT.innerHTML = `
    <div class="app-shell">
      <aside class="sidebar">
        <div class="sidebar-brand">
          <img class="brand-logo" src="static/public/banco-pan-logo-crop.png" alt="Banco PAN">
          <img class="brand-simbolo" src="static/public/banco-pan-simbolo.png" alt="Banco PAN">
        </div>
        <div class="sidebar-product">
          <div class="sidebar-product-label">Backoffice</div>
          <div class="sidebar-product-name">Relatórios eLaw</div>
        </div>
        <nav class="sidebar-nav">
          <div class="nav-section-label">Operação</div>
          <button class="nav-item is-active" data-action="go-index">${ICONS.list}<span>Execuções</span></button>
          <button class="nav-item" data-action="open-agenda">${ICONS.clock}<span>Agendamento</span></button>
          <button class="nav-item" data-action="open-credenciais">${ICONS.key}<span>Credenciais</span></button>
        </nav>
        <div class="sidebar-footer">
          <div class="sidebar-user" id="sidebarUser"></div>
          <div>Automação eLaw · CPJ</div>
        </div>
      </aside>

      <div class="main">
        <header class="topbar">
          <nav class="breadcrumb" id="breadcrumb"></nav>
          <div class="topbar-status" id="topbarStatus"></div>
        </header>

        <main class="content">
          <div class="container">
            <div class="alert alert-warn" id="warning" hidden></div>
            <div id="screen"></div>
          </div>
        </main>
      </div>
    </div>
    <div id="modalRoot"></div>
    <div class="toast" id="toast" hidden></div>`;

  const $ = (id) => document.getElementById(id);
  const modalRoot = $('modalRoot');
  const toast = $('toast');

  // ------------------------------------------------------------- helpers

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function pad(n) { return String(n).padStart(2, '0'); }

  function sameId(a, b) {
    return a != null && b != null && String(a) === String(b);
  }

  function findExec(id) {
    return state.execucoes.find((e) => sameId(e.id, id)) || null;
  }

  function liveStatus(e) {
    return sameId(e.id, state.liveId) && state.running ? 'running' : e.status;
  }

  function flash(msg, kind = 'info') {
    toast.className = `toast toast-${kind}`;
    toast.textContent = msg;
    toast.hidden = false;
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { toast.hidden = true; }, 4200);
  }

  function fetchJSON(url, options) {
    return fetch(url, options).then(async (r) => {
      if (!r.ok) {
        let msg = r.statusText;
        try { const body = await r.json(); msg = body.detail || msg; } catch (e) {}
        throw new Error(msg);
      }
      return r.status === 204 ? null : r.json();
    });
  }

  // Assinatura do estado visível. O polling traz o estado o tempo todo;
  // só redesenhamos quando algo mudou, senão os nós são recriados entre
  // mousedown e mouseup e os cliques se perdem.
  let lastKey = null;
  function stateKey() {
    return JSON.stringify([
      state.screen,
      state.selectedId,
      state.liveId,
      state.running,
      state.execucoes.map((e) => [e.id, e.status, e.inicio, e.fim, e.usuario, e.erro ? 1 : 0, (e.relatorios || []).length]),
    ]);
  }

  // ------------------------------------------------------------- avisos

  function renderWarning() {
    const msgs = [];
    if (state.warnConfig) msgs.push('Credenciais do eLaw não configuradas — clique em "Credenciais" antes de executar.');
    const box = $('warning');
    box.hidden = msgs.length === 0;
    box.innerHTML = msgs.map((m) => `<div>${esc(m)}</div>`).join('');
  }

  // ------------------------------------------------------------- tela: execuções

  function renderTopbar() {
    const crumb = $('breadcrumb');
    crumb.innerHTML = state.screen === 'detail' && state.selectedId != null
      ? `<button class="breadcrumb-link" data-action="go-index">Relatórios</button>
         <span class="breadcrumb-sep">/</span>
         <span class="breadcrumb-current">Execução #${esc(state.selectedId)}</span>`
      : '<span class="breadcrumb-current">Relatórios</span>';
    $('topbarStatus').innerHTML = state.running ? '<span class="dot dot-azul"></span> Execução em andamento' : '';
  }

  function renderIndexScreen() {
    $('screen').innerHTML = `
      <div class="page-header">
        <div>
          <h1>Relatórios</h1>
          <p class="subtitle">Extração automatizada dos relatórios DADOS DO PROCESSO, ESCRITÓRIO - TAREFAS e PAUTA GERAL.</p>
        </div>
        <div class="page-actions">
          <button class="btn btn-neutral" data-action="open-agenda" title="Configurar agendamento">${ICONS.clock}<span id="btnAgendarText"></span></button>
          <button class="btn btn-neutral" data-action="open-credenciais">${ICONS.key}<span>Credenciais</span></button>
          <button class="btn btn-primary" id="btnExecutar" data-action="executar"></button>
        </div>
      </div>
      <div class="panel">
        <div class="panel-header">
          <div>
            <h2 class="panel-title">Histórico de execuções</h2>
            <p class="panel-subtitle">Clique em uma execução para ver os detalhes.</p>
          </div>
          <button class="btn btn-neutral btn-small" data-action="atualizar">${ICONS.refresh} Atualizar</button>
        </div>
        <div class="table">
          <div class="table-header table-header--exec">
            <span>Execução</span><span>Início</span><span>Usuário</span><span>Status</span><span></span>
          </div>
          <div id="listBody"></div>
        </div>
      </div>`;
    renderList();
    updateExecutarButton();
    updateAgendaButton();
  }

  function renderList() {
    const body = $('listBody');
    if (!body) return;
    if (state.execucoes.length === 0) {
      body.innerHTML = '<div class="table-empty">Nenhuma execução ainda.</div>';
      return;
    }
    body.innerHTML = state.execucoes.map((e) => {
      const s = liveStatus(e);
      return `
        <div class="table-row table-row--exec" data-action="select" data-id="${esc(e.id)}">
          <span class="row-name">Execução #${esc(e.id)}</span>
          <span class="row-muted">${esc(e.inicio || '-')}</span>
          <span class="row-muted">${esc(e.usuario || '-')}</span>
          <span><span class="badge badge-${STATUS_CAT[s] || 'cinza'}">${esc(STATUS_LABEL[s] || s)}</span></span>
          <span class="row-chevron">${ICONS.chevron}</span>
        </div>`;
    }).join('');
  }

  function updateExecutarButton() {
    const b = $('btnExecutar');
    if (!b) return;
    b.innerHTML = state.running ? 'Cancelar' : `${ICONS.play} Executar agora`;
    b.classList.toggle('btn-primary', !state.running);
    b.classList.toggle('btn-neutral', state.running);
  }

  function updateAgendaButton() {
    const el = $('btnAgendarText');
    if (!el) return;
    const s = state.schedule;
    el.textContent = s && s.enabled ? `${pad(s.hour || 0)}:${pad(s.minute || 0)}` : 'Agendar';
  }

  // ------------------------------------------------------------- tela: detalhes

  function renderDetailScreen() {
    $('screen').innerHTML = `
      <div class="page-header">
        <div>
          <div class="page-title">
            <h1 id="detTitle"></h1>
            <span id="detBadge"></span>
          </div>
          <p class="subtitle" id="detSub"></p>
        </div>
        <div class="page-actions" id="detActions"></div>
      </div>

      <div class="panel">
        <div class="panel-header"><h2 class="panel-title">Resumo da execução</h2></div>
        <div class="panel-body" id="detailInfo"></div>
      </div>

      <div class="detail-reports" id="detailReports"></div>

      <div class="panel">
        <div class="panel-header">
          <h2 class="panel-title">Logs</h2>
          <div class="logs-actions">
            <button class="btn btn-neutral btn-small" data-action="copiar-logs">Copiar</button>
            <a class="btn btn-neutral btn-small" id="btnAbrir" href="#" download>${ICONS.download} Abrir arquivo</a>
          </div>
        </div>
        <div class="panel-body"><div class="log-box" id="logBox"></div></div>
      </div>`;
    renderDetailHead();
    loadLogs();
  }

  // Atualiza cabeçalho e resumo sem tocar no log (que é preenchido à parte).
  function renderDetailHead() {
    const r = findExec(state.selectedId);
    if (!r || !$('detTitle')) return;
    const isLive = sameId(r.id, state.liveId);
    const status = isLive && state.running ? 'running' : r.status;
    const cat = STATUS_CAT[status] || 'cinza';

    $('detTitle').textContent = `Execução #${r.id}`;
    $('detBadge').innerHTML = `<span class="badge badge-${cat}">${esc(STATUS_LABEL[status] || status)}</span>`;
    $('detSub').textContent = `Iniciada em ${r.inicio || '-'}${r.usuario && r.usuario !== '-' ? ' · Usuário: ' + r.usuario : ''}${r.retentativa_de != null ? ' · Retentativa da execução #' + r.retentativa_de : ''}`;

    // Botão de cancelar só aparece na execução que está rodando agora.
    const btnCancelar = isLive && state.running
      ? '<button class="btn btn-neutral" data-action="cancelar-execucao">Cancelar execução</button>'
      : '';
    $('detActions').innerHTML = `${btnCancelar}<button class="btn btn-ghost" data-action="go-index">${ICONS.back} Voltar</button>`;

    // Relatórios prontos para baixar ficam logo abaixo do resumo.
    const relatorios = (r.relatorios || []).map((nome) => `
      <button class="btn btn-neutral" data-action="baixar-relatorio" data-id="${esc(r.id)}" data-nome="${esc(nome)}">${ICONS.download} ${esc(nome)}</button>`).join('');
    $('detailReports').innerHTML = relatorios;

    const erro = !isLive && status === 'error' && r.erro ? `<div class="msg-box">${esc(r.erro)}</div>` : '';
    $('detailInfo').innerHTML = `
      <dl class="info-grid">
        <div class="info-item"><dt>Início</dt><dd>${esc(r.inicio || '-')}</dd></div>
        <div class="info-item"><dt>Usuário</dt><dd>${esc(r.usuario || '-')}</dd></div>
        <div class="info-item"><dt>Concluída em</dt><dd>${esc(r.fim || '-')}</dd></div>
        <div class="info-item"><dt>Relatórios</dt><dd>${(r.relatorios || []).length}</dd></div>
      </dl>
      ${erro}`;

    $('btnAbrir').href = `api/logs/${r.id}/download`;
  }

  function renderLogLines(container, linhas) {
    for (const l of linhas) {
      const line = document.createElement('div');
      line.className = 'log-line';
      line.innerHTML = `
        <span class="log-time">${esc(l.t || '')}</span>
        <span class="log-level log-level-${esc(l.lvl || '')}">${esc(l.lvl || '')}</span>
        <span class="log-msg">${esc(l.msg || '')}</span>`;
      container.appendChild(line);
    }
  }

  async function loadLogs() {
    const logBox = $('logBox');
    if (!logBox) return;
    logBox.innerHTML = '';
    const id = state.selectedId;
    if (sameId(id, state.liveId) && state.running) {
      // Execução em andamento: as linhas chegam pelo polling, a partir do início.
      state.log = { runId: id, offset: 0, live: true };
      pollNow();
      return;
    }
    state.log = { runId: id, offset: 0, live: false };

    let data = null;
    try { data = await fetchJSON(`api/logs/${id}`); } catch (e) {}
    if (!sameId(id, state.selectedId) || !$('logBox')) return; // usuário trocou de tela no meio
    if (!data || !data.encontrado) {
      logBox.innerHTML = '<div class="log-line"><span class="log-msg">Log não encontrado para essa execução.</span></div>';
      return;
    }
    renderLogLines(logBox, data.linhas);
    logBox.scrollTop = logBox.scrollHeight;
  }

  // O arquivo vem direto do S3 (URL pré-assinada): relatórios grandes não
  // passam pelo proxy do Maestro.
  async function baixarRelatorio(btn) {
    const { id, nome } = btn.dataset;
    btn.disabled = true;
    try {
      const data = await fetchJSON(`api/relatorios/${encodeURIComponent(id)}/${encodeURIComponent(nome)}`);
      window.location.assign(data.url);
    } catch (e) {
      flash(e.message, 'error');
    } finally {
      setTimeout(() => { btn.disabled = false; }, 1500);
    }
  }

  function copiarLogs() {
    const logBox = $('logBox');
    if (!logBox) return;
    const texto = Array.from(logBox.querySelectorAll('.log-line'))
      .map((line) => line.textContent.replace(/\s+/g, ' ').trim())
      .join('\n');
    try {
      navigator.clipboard.writeText(texto).catch(() => flash('Não foi possível copiar.', 'error'));
    } catch (e) {
      flash('Não foi possível copiar.', 'error');
      return;
    }
    flash('Log copiado para a área de transferência.', 'success');
  }

  // ------------------------------------------------------------- roteamento

  // Monta a tela certa. Só reconstrói o DOM quando a tela muda (ou quando
  // force é verdadeiro); nas demais atualizações mexe só nos trechos vivos.
  function renderScreen(force = false) {
    if (state.screen === 'detail' && !findExec(state.selectedId)) {
      state.screen = 'index';
      state.selectedId = null;
    }
    const key = state.screen === 'detail' ? `detail:${state.selectedId}` : 'index';
    if (force || key !== state.screenKey) {
      state.screenKey = key;
      if (state.screen === 'detail') renderDetailScreen();
      else renderIndexScreen();
    } else if (state.screen === 'detail') {
      renderDetailHead();
    } else {
      renderList();
      updateExecutarButton();
      updateAgendaButton();
    }
    renderTopbar();
    lastKey = stateKey();
  }

  function goIndex(push = true) {
    state.screen = 'index';
    state.selectedId = null;
    if (push) history.pushState({}, '', location.pathname);
    renderScreen(true);
  }

  function goDetail(id, push = true) {
    const r = findExec(id);
    if (!r) return;
    state.screen = 'detail';
    state.selectedId = r.id;
    if (push) history.pushState({ execucao: r.id }, '', `?execucao=${encodeURIComponent(r.id)}`);
    renderScreen(true);
  }

  function execucaoDaUrl() {
    const id = new URLSearchParams(location.search).get('execucao');
    return id ? findExec(id) : null;
  }

  window.addEventListener('popstate', () => {
    const r = execucaoDaUrl();
    if (r) goDetail(r.id, false);
    else goIndex(false);
  });

  // ------------------------------------------------------------- dados

  async function refreshExecucoes() {
    const data = await fetchJSON('api/execucoes');
    state.execucoes = data.execucoes;
    state.liveId = data.live_execucao_id;
    state.running = data.running;
    state.warnConfig = !data.config_ok;
    renderWarning();
    renderScreen();
  }

  function loadSchedule() {
    return fetchJSON('api/schedules').then((data) => {
      const schedules = data.schedules || [];
      state.schedule = schedules.length > 0 ? schedules[0] : null;
    }).catch(() => {
      state.schedule = null;
    }).finally(updateAgendaButton);
  }

  // ------------------------------------------------------------- modais

  function openModal(variant, innerHtml) {
    modalRoot.innerHTML = `
      <div class="modal-overlay">
        <div class="modal-box modal-box--${variant}" role="dialog" aria-modal="true">${innerHtml}</div>
      </div>`;
    const overlay = modalRoot.querySelector('.modal-overlay');
    overlay.addEventListener('click', (e) => { if (e.target === overlay) closeModal(); });
    return modalRoot.querySelector('.modal-box');
  }

  function closeModal() {
    modalRoot.innerHTML = '';
  }

  function askYesNo(titulo, mensagem) {
    return new Promise((resolve) => {
      const box = openModal('confirm', `
        <div class="modal-header"><h2>${esc(titulo)}</h2></div>
        <div class="modal-body"><p class="modal-plain">${esc(mensagem)}</p></div>
        <div class="modal-footer">
          <button class="btn btn-neutral" id="confNao">Não</button>
          <button class="btn btn-primary" id="confSim">Sim</button>
        </div>`);
      box.querySelector('#confSim').onclick = () => { closeModal(); resolve(true); };
      box.querySelector('#confNao').onclick = () => { closeModal(); resolve(false); };
    });
  }

  async function openCredenciais() {
    let data;
    try {
      data = await fetchJSON('api/credenciais');
    } catch (e) {
      flash(e.message, 'error');
      return;
    }
    const box = openModal('credenciais', `
      <div class="modal-header">
        <h2>Credenciais do eLaw</h2>
        <button class="modal-close" data-action="close-modal" title="Fechar">${ICONS.close}</button>
      </div>
      <div class="modal-body">
        <p class="modal-subtle">Usadas pelo robô para fazer login automaticamente no eLaw, inclusive nos agendamentos. Ficam salvas no servidor, com a senha cifrada, e valem para todos os usuários.</p>
        ${data.atualizado_por ? `<p class="modal-subtle">Última alteração: ${esc(data.atualizado_por)}${data.atualizado_em ? ' em ' + esc(data.atualizado_em) : ''}.</p>` : ''}
        <label class="field-label" for="credEmail">E-mail</label>
        <input type="text" id="credEmail" class="field" value="${esc(data.email || '')}">
        <label class="field-label" for="credSenha">Senha</label>
        <div class="password-field">
          <input type="password" id="credSenha" class="field">
          <button type="button" class="btn-toggle-password" id="btnToggleSenha" title="Mostrar/ocultar senha">${ICONS.eye}</button>
        </div>
        <div class="field-hint">${data.tem_senha ? 'Deixe em branco para manter a atual' : 'Digite a senha'}</div>
        <div class="field-error" id="credError"></div>
      </div>
      <div class="modal-footer">
        <button class="btn btn-neutral" data-action="close-modal">Cancelar</button>
        <button class="btn btn-primary" id="credSalvar">Salvar</button>
      </div>`);

    const credEmail = box.querySelector('#credEmail');
    const credSenha = box.querySelector('#credSenha');
    const credError = box.querySelector('#credError');
    const toggle = box.querySelector('#btnToggleSenha');

    toggle.addEventListener('click', (e) => {
      e.preventDefault();
      const mostrar = credSenha.type === 'password';
      credSenha.type = mostrar ? 'text' : 'password';
      toggle.innerHTML = mostrar ? ICONS.eyeOff : ICONS.eye;
    });

    box.querySelector('#credSalvar').onclick = () => {
      const email = credEmail.value.trim();
      const senha = credSenha.value;
      if (!email) {
        credError.textContent = 'Preencha o e-mail.';
        return;
      }
      fetchJSON('api/credenciais', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, senha: senha || null }),
      })
        .then(() => {
          closeModal();
          flash('Credenciais salvas.', 'success');
          return refreshExecucoes();
        })
        .catch((e) => { credError.textContent = e.message; });
    };
  }

  function openAgenda() {
    const s = state.schedule;
    const hour = s ? (s.hour ?? 8) : 8;
    const minute = s ? pad(s.minute || 0) : '00';
    const enabled = s ? !!s.enabled : true;
    const days = s ? (s.days || []) : [0, 1, 2, 3, 4];

    const horaOpts = Array.from({ length: 24 }, (_, h) =>
      `<option value="${h}" ${h === hour ? 'selected' : ''}>${pad(h)}:00</option>`).join('');
    const diasHtml = DIAS.map((nome, i) => `
      <label class="checkbox-label"><input type="checkbox" class="day-check" value="${i}" ${days.includes(i) ? 'checked' : ''}><span>${nome}</span></label>`).join('');

    const box = openModal('agenda', `
      <div class="modal-header">
        <h2>Agendar execução diária</h2>
        <button class="modal-close" data-action="close-modal" title="Fechar">${ICONS.close}</button>
      </div>
      <div class="modal-body">
        <p class="modal-subtle">Defina a hora e os dias em que executar automaticamente.</p>
        <div class="time-picker">
          <div>
            <label class="field-label" for="scheduleHour">Hora</label>
            <select id="scheduleHour" class="field">${horaOpts}</select>
          </div>
          <div>
            <label class="field-label" for="scheduleMinute">Minuto</label>
            <input type="number" id="scheduleMinute" class="field" min="0" max="59" value="${minute}">
          </div>
        </div>
        <label class="field-label">Dias da semana</label>
        <div class="days-picker">${diasHtml}</div>
        <label class="checkbox-label" style="margin-top: 12px;">
          <input type="checkbox" id="scheduleEnabled" ${enabled ? 'checked' : ''}>
          <span>Ativar agendamento</span>
        </label>
        <div class="field-error" id="scheduleError"></div>
      </div>
      <div class="modal-footer">
        <button class="btn btn-neutral" data-action="close-modal">Cancelar</button>
        <button class="btn btn-primary" id="scheduleSave">Salvar</button>
      </div>`);

    const scheduleHour = box.querySelector('#scheduleHour');
    const scheduleMinute = box.querySelector('#scheduleMinute');
    const scheduleEnabled = box.querySelector('#scheduleEnabled');
    const scheduleError = box.querySelector('#scheduleError');
    const dayChecks = box.querySelectorAll('.day-check');

    scheduleMinute.addEventListener('change', () => {
      let val = parseInt(scheduleMinute.value, 10) || 0;
      if (val < 0) val = 0;
      if (val > 59) val = 59;
      scheduleMinute.value = val;
    });

    box.querySelector('#scheduleSave').onclick = () => {
      const h = parseInt(scheduleHour.value, 10);
      let m = parseInt(scheduleMinute.value, 10) || 0;
      if (m < 0) m = 0;
      if (m > 59) m = 59;
      const selDays = Array.from(dayChecks).filter((c) => c.checked).map((c) => parseInt(c.value, 10));

      scheduleError.textContent = '';
      if (isNaN(h) || h < 0 || h > 23) {
        scheduleError.textContent = 'Hora deve estar entre 0 e 23';
        return;
      }
      if (!selDays.length) {
        scheduleError.textContent = 'Selecione pelo menos um dia';
        return;
      }

      const atual = state.schedule;
      const method = atual ? 'PUT' : 'POST';
      const url = atual ? `api/schedules/${atual._id}` : 'api/schedules';
      fetchJSON(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ hour: h, minute: m, days: selDays, enabled: scheduleEnabled.checked }),
      })
        .then(() => {
          closeModal();
          flash('Agendamento salvo com sucesso.', 'success');
          return loadSchedule();
        })
        .catch((e) => { scheduleError.textContent = e.message; });
    };
  }

  // ------------------------------------------------------------- ações

  const ACAO_RETENTATIVA = {
    reaproveitar: { icone: '✓', texto: 'já baixado, reaproveita' },
    so_baixar: { icone: '↓', texto: 'gerado, falta baixar: só baixa' },
    gerar: { icone: '↻', texto: 'não gerado: gera de novo' },
  };

  function htmlOpcaoRetentar(ret) {
    if (!ret) {
      return `
        <button class="modal-option" id="execRetentar" disabled>
          <strong>Retentar execução anterior</strong>
          <span>Nenhuma execução anterior para retentar.</span>
        </button>`;
    }
    const relatorios = Array.isArray(ret.relatorios) ? ret.relatorios : [];
    const itens = relatorios.map((rel) => {
      const a = ACAO_RETENTATIVA[rel.acao] || { icone: '•', texto: rel.acao };
      return `<li class="retentativa-item retentativa-item--${esc(rel.acao)}">
        <span class="retentativa-icone" aria-hidden="true">${a.icone}</span>
        <span class="retentativa-texto">${esc(rel.nome)} — ${esc(a.texto)}</span>
      </li>`;
    }).join('');
    const tudoBaixado = relatorios.length > 0 && relatorios.every((rel) => rel.acao === 'reaproveitar');
    return `
      <button class="modal-option" id="execRetentar">
        <strong>Retentar execução #${esc(ret.execucao_id)}</strong>
        <span>Iniciada em ${esc(ret.inicio || '-')}</span>
        ${itens ? `<ul class="retentativa-lista">${itens}</ul>` : ''}
        ${tudoBaixado ? '<span class="retentativa-aviso">Todos já foram baixados: a nova execução só copia os arquivos.</span>' : ''}
      </button>`;
  }

  async function escolherModoExecucao() {
    let ret = null;
    try {
      ret = await fetchJSON('api/retentativa');
    } catch (e) {
      flash(e.message, 'error');
      ret = null;
    }
    return new Promise((resolve) => {
      const box = openModal('executar', `
        <div class="modal-header">
          <h2>Executar robô</h2>
          <button class="modal-close" data-action="close-modal" title="Fechar">${ICONS.close}</button>
        </div>
        <div class="modal-body">
          <p class="modal-subtle">Como você quer executar o robô agora?</p>
          <div class="modal-options">
            ${htmlOpcaoRetentar(ret)}
            <button class="modal-option" id="execTudo">
              <strong>Gerar tudo novamente</strong>
              <span>Gera os 3 relatórios do zero numa nova pasta, sem reaproveitar nada.</span>
            </button>
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-neutral" id="execCancelar">Cancelar</button>
        </div>`);
      if (ret) {
        box.querySelector('#execRetentar').onclick = () => {
          closeModal();
          resolve({ modo: 'retentar', execucao_id: ret.execucao_id });
        };
      }
      box.querySelector('#execTudo').onclick = () => { closeModal(); resolve({ modo: 'tudo' }); };
      box.querySelector('#execCancelar').onclick = () => { closeModal(); resolve(null); };
      // Fechado pelo X, Escape ou clique fora: trata como cancelado. (Se um
      // botão acima já resolveu, este resolve(null) não tem efeito.)
      const obs = new MutationObserver(() => {
        if (!box.isConnected) { obs.disconnect(); resolve(null); }
      });
      obs.observe(modalRoot, { childList: true });
    });
  }

  async function cancelarExecucao() {
    const sim = await askYesNo('Cancelar execução', 'Cancelar a execução em andamento? Isso fecha o navegador e interrompe tudo que estiver rodando agora.');
    if (!sim) return;
    try {
      await fetchJSON('api/cancelar', { method: 'POST' });
      flash('Cancelamento solicitado, aguarde a interrupção...', 'warn');
    } catch (e) {
      flash(e.message, 'error');
    }
  }

  async function executar() {
    if (state.running) {
      await cancelarExecucao();
      return;
    }
    const escolha = await escolherModoExecucao();
    if (!escolha) return;
    let novoId;
    try {
      const data = await fetchJSON('api/executar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(escolha),
      });
      novoId = data.execucao_id;
    } catch (e) {
      flash(e.message, 'error');
      return;
    }
    flash('Execução iniciada.', 'success');
    state.liveId = novoId;
    state.running = true;
    // Falha no refresh não desfaz a execução que já foi aceita pelo servidor.
    try {
      await refreshExecucoes();
    } catch (e) {
      flash(e.message, 'error');
    }
    if (findExec(novoId)) goDetail(novoId);
  }

  // ------------------------------------------------------------- eventos

  document.addEventListener('click', (event) => {
    const el = event.target.closest('[data-action]');
    if (!el || el.disabled) return;
    switch (el.dataset.action) {
      case 'go-index': goIndex(); break;
      case 'select': {
        const r = state.execucoes.find((e) => sameId(e.id, el.dataset.id));
        if (r) goDetail(r.id);
        break;
      }
      case 'open-agenda': openAgenda(); break;
      case 'open-credenciais': openCredenciais(); break;
      case 'executar': executar(); break;
      case 'cancelar-execucao': cancelarExecucao(); break;
      case 'atualizar':
        refreshExecucoes().catch((e) => flash(e.message, 'error'));
        break;
      case 'copiar-logs': copiarLogs(); break;
      case 'baixar-relatorio': baixarRelatorio(el); break;
      case 'close-modal': closeModal(); break;
      default: break;
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && modalRoot.innerHTML) closeModal();
  });

  // ------------------------------------------------------------- polling
  // O proxy do Maestro não suporta WebSocket/SSE/streaming: o estado da
  // execução e as linhas novas do log vêm de GET api/ao-vivo, sempre em
  // requisições curtas.

  const POLL_RUNNING_MS = 1500;
  const POLL_IDLE_MS = 10000;
  const POLL_HIDDEN_MS = 15000;
  const POLL_MAX_LINHAS = 2000;

  let pollTimer = null;
  let pollInFlight = false;
  let pollAgain = false;

  function appendLiveLines(linhas) {
    const logBox = $('logBox');
    if (!logBox || !linhas.length) return;
    const estavaNoFim = logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 4;
    renderLogLines(logBox, linhas);
    if (estavaNoFim) logBox.scrollTop = logBox.scrollHeight;
  }

  // Retorna true se ainda há linhas pendentes (pedir de novo já).
  async function poll() {
    const pedido = { ...state.log };
    const querLog = pedido.live && state.screen === 'detail' && sameId(pedido.runId, state.selectedId);
    const qs = querLog ? `?run_id=${encodeURIComponent(pedido.runId)}&offset=${pedido.offset}` : '';
    const data = await fetchJSON(`api/ao-vivo${qs}`);

    const wasRunning = state.running;
    const prevLive = state.liveId;
    state.liveId = data.live_execucao_id;
    state.running = data.running;

    let maisLinhas = false;
    // Só aplica se o log exibido ainda é o mesmo do pedido (o usuário pode
    // ter trocado de tela ou recarregado o log enquanto a resposta vinha).
    if (querLog && data.buffer && state.log.live
        && sameId(state.log.runId, pedido.runId) && state.log.offset === pedido.offset) {
      appendLiveLines(data.linhas || []);
      state.log.offset = data.offset;
      maisLinhas = (data.linhas || []).length >= POLL_MAX_LINHAS;
    }

    if (state.liveId != null && data.live_downloads) {
      const r = findExec(state.liveId);
      if (r) {
        const nomes = Object.keys(data.live_downloads);
        if (nomes.length && nomes.some((n) => !(r.relatorios || []).includes(n))) {
          r.relatorios = nomes;
        }
      }
    }

    if (wasRunning && !state.running) {
      // Atualiza botão e topo já, mesmo que o refresh falhe logo em seguida.
      renderScreen();
      refreshExecucoes().then(() => {
        // Recarrega o log completo (do S3) se a execução que terminou estava aberta.
        if (state.screen === 'detail' && sameId(state.selectedId, prevLive)) renderScreen(true);
      }).catch(() => {});
    } else if (!wasRunning && state.running && !findExec(state.liveId)) {
      // Execução iniciada em outra aba/por agendamento: traz para a lista.
      refreshExecucoes().catch(() => {});
    } else if (stateKey() !== lastKey) {
      renderScreen();
    }
    return maisLinhas;
  }

  async function pollLoop() {
    pollInFlight = true;
    let mais = false;
    try {
      mais = await poll();
    } catch (e) {
      // Falha transitória: tenta de novo no próximo ciclo.
    } finally {
      pollInFlight = false;
      let delay = state.running ? POLL_RUNNING_MS : POLL_IDLE_MS;
      if (document.hidden) delay = POLL_HIDDEN_MS;
      if (mais || pollAgain) delay = 0;
      pollAgain = false;
      clearTimeout(pollTimer);
      pollTimer = setTimeout(pollLoop, delay);
    }
  }

  function pollNow() {
    if (pollInFlight) {
      pollAgain = true;
      return;
    }
    clearTimeout(pollTimer);
    pollLoop();
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pollNow();
  });

  // ------------------------------------------------------------- boot

  function loadMe() {
    return fetchJSON('api/me').then((me) => {
      const el = $('sidebarUser');
      el.textContent = me && me.nome ? me.nome : '';
      el.title = me && me.nome ? `Conectado como ${me.nome}` : '';
    }).catch(() => {});
  }

  async function boot() {
    renderScreen(true);
    loadMe();
    loadSchedule();
    try {
      await refreshExecucoes();
    } catch (e) {
      flash(e.message, 'error');
    }
    // Abre a tela de detalhes se a URL trouxer ?execucao=<id> (ex.: ao recarregar).
    const r = execucaoDaUrl();
    if (r) goDetail(r.id, false);
    pollNow();
  }

  boot();
})();
