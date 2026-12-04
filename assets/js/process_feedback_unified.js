/**
 * Process Feedback System — Controlador Unificado v3.0 (SIGMA-PLI) no SICARD
 *
 * Mesmo controlador do SIGMA-PLI (process_feedback_unified.js): overlay de
 * progresso com tarefas, segmentos e log; modais de resultado (sucesso,
 * parcial, erro com relatório); modal de confirmação e de credencial.
 * No SIGMA o componente vem de componente_process_feedback_system.html; aqui
 * o próprio script o injeta, então funciona em qualquer página e iframe.
 *
 * Captura (igual ao SIGMA):
 *   ProcessFeedback.processar(fetchFn, onSuccess, onError)
 *     → stream (SSE/NDJSON) passa pelo roteador de eventos;
 *     → JSON com resposta ok abre o modal de sucesso; resposta de erro, o de erro;
 *     → falha de rede abre o modal de erro.
 *   Eventos: task, log|step, progress, task_complete, done|success, partial, error.
 *   Monitor de atividade: distingue contato com o servidor de avanço do trabalho.
 *   Erros do FastAPI (detail em lista com loc/msg) viram linhas legíveis.
 *
 * Integração SICARD (seção no fim): ProcessFeedback.acompanhar(job) traduz os
 * retratos de job do servidor (etapa_atual, logs, percentual, eventos_url) para
 * os mesmos eventos; ProcessFeedback.permitirCancelamento(fn) liga o botão.
 *
 * Globals: ProcessFeedback, ProcessFeedbackV2 (alias), StatusFeedback,
 * ProcessFeedbackSystem, StatusFeedbackSystem, ConfirmFeedbackSystem,
 * CredentialFeedbackSystem.
 */
(function () {
    'use strict';
    /* Página que inclui o script duas vezes mantém um único controlador. */
    if (window.ProcessFeedbackSystem && window.ProcessFeedback) return;

    /* ── Helpers ── */
    const q = (sel, ctx) => (ctx || document).querySelector(sel);
    const esc = (s) => { if (s == null || s === '') return ''; const d = document.createElement('div'); d.textContent = String(s); return d.innerHTML; };
    const pfsText = (attr, text, ctx) => { const el = q(`[data-pfs="${attr}"]`, ctx); if (el) el.textContent = text == null ? '' : String(text); };
    /* Nos desfechos, passe um resultado por linha em message e uma linha em branco antes da orientação. */
    const pfsParagrafos = (attr, text, ctx) => {
        const el = q(`[data-pfs="${attr}"]`, ctx);
        if (!el) return;
        el.replaceChildren();
        String(text ?? '').split(/\n\s*\n/).forEach(bloco => {
            const paragrafo = document.createElement('span');
            paragrafo.className = 'pfs-result-paragraph';
            bloco.split('\n').filter(linha => linha.trim()).forEach(linha => {
                const span = document.createElement('span');
                span.className = 'pfs-result-line';
                span.textContent = linha;
                paragrafo.appendChild(span);
            });
            if (paragrafo.childNodes.length) el.appendChild(paragrafo);
        });
    };

    const _STATUS_HTTP = {
        400: 'requisição inválida', 401: 'sessão ausente ou expirada', 403: 'acesso negado ao perfil atual',
        404: 'registro ou recurso não encontrado', 409: 'conflito com o estado atual do registro',
        413: 'conteúdo maior que o limite aceito', 422: 'dados rejeitados pela validação do servidor',
        429: 'excesso de requisições em pouco tempo', 500: 'erro interno do servidor',
        502: 'serviço intermediário sem resposta válida', 503: 'serviço, banco ou storage indisponível',
        504: 'tempo de resposta do servidor esgotado'
    };
    const _descreverStatus = (s) => _STATUS_HTTP[s] || (s >= 500 ? 'falha no servidor' : 'requisição recusada');

    const _SOLUCOES_POR_MENSAGEM = [
        [/prazo deve ser futuro|data limite.*(futur|posterior)/i,
            'Informe no campo "Data limite" uma data posterior a hoje e salve novamente. Se a coleta já estiver encerrada, a nova data reabre o julgamento.'],
        [/sess[aã]o (expirada|inv[aá]lida)|n[aã]o autenticad/i, 'Entre novamente no sistema e repita a ação.'],
        [/e-?mails? duplicad/i, 'Remova os e-mails repetidos da lista de colaboradores e salve novamente.'],
        [/j[aá] existe outro julgamento aberto|j[aá] possui outro julgamento aberto/i,
            'Encerre o outro julgamento aberto para a mesma origem (Gestão de julgamentos AHP) e repita a ação.'],
        [/n[aã]o foi poss[ií]vel comunicar|failed to fetch|networkerror/i,
            'Verifique a conexão com a internet/VPN e se o servidor está no ar; depois repita a ação.']
    ];

    function _sugerirSolucao(n) {
        const texto = `${n.message} ${(n.details || []).join(' ')}`;
        for (const [padrao, solucao] of _SOLUCOES_POR_MENSAGEM) if (padrao.test(texto)) return solucao;
        const acao = n.action ? ` a ação "${n.action}"` : ' a ação';
        const campo = n.campo ? ` (campo "${n.campo}")` : '';
        switch (n.status) {
            case 400: case 422: return `Corrija o dado indicado na mensagem${campo} e repita${acao}.`;
            case 401: return `Sua sessão expirou. Entre novamente no sistema e repita${acao}.`;
            case 403: return 'Seu perfil no SICARD não possui a permissão necessária. Solicite a verificação do perfil ao responsável pelos acessos.';
            case 404: return 'O registro pode ter sido excluído ou alterado. Recarregue a página para atualizar os dados e tente de novo.';
            case 409: return 'Confira o motivo do conflito na mensagem do servidor. Se não houver orientação ou se o bloqueio persistir, baixe o relatório e envie ao suporte.';
            case 413: return 'Reduza o tamanho do arquivo ou divida o envio em partes menores.';
            case 429: return `Aguarde alguns segundos e repita${acao}.`;
            case 500: return 'Falha interna do servidor. Baixe este relatório e envie ao suporte; o rastreamento completo fica no log do servidor.';
            case 502: case 503: case 504: return `O serviço (banco de dados ou storage) não respondeu. Aguarde alguns instantes e repita${acao}; se persistir, acione o suporte com este relatório.`;
            default: return `Repita${acao}. Se o erro persistir, baixe este relatório e envie ao suporte.`;
        }
    }

    /* ============================================================
       Componente (equivalente a componente_process_feedback_system.html)
       ============================================================ */
    const COMPONENTE = `
<button type="button" id="pfsReopen" class="pfs-reopen" hidden>Ver acompanhamento</button>
<div class="pfs-overlay" id="pfsProgressOverlay">
  <div class="pfs-box" id="pfsProgressBox" role="dialog" aria-modal="true" aria-labelledby="pfsFlowTitle" tabindex="-1">
    <div class="pfs-header pfs-header--progress">
      <div class="pfs-header-icon"><i class="fas fa-cog fa-spin" aria-hidden="true"></i></div>
      <div class="pfs-header-text">
        <h3 id="pfsProgressTitle" data-pfs="progress-title">Processando</h3>
        <p data-pfs="progress-current-task">Iniciando processo...</p>
      </div>
      <button type="button" class="pfs-close" id="pfsProgressClose" aria-label="Ocultar acompanhamento" title="Ocultar acompanhamento"><i class="fas fa-minus" aria-hidden="true"></i></button>
    </div>
    <div class="pfs-body">
      <h2 id="pfsFlowTitle" class="pfs-flow-title"><i class="fas fa-cogs" aria-hidden="true"></i><span data-pfs="flow-title">Processamento</span></h2>
      <p class="pfs-progress-guidance"><i class="fas fa-info-circle" aria-hidden="true"></i><span>Mantenha esta página aberta para acompanhar o resultado. Ocultar este painel não cancela o processamento.</span></p>
      <section class="pfs-current-stage" aria-label="Etapa atual">
        <h4>Etapa Atual</h4>
        <p class="pfs-progress-description" role="status" aria-live="polite" data-pfs="current-summary">Preparando a execução...</p>
      </section>
      <section id="pfsHierarchy" class="pfs-hierarchy" aria-label="Andamento do processamento" hidden></section>
      <dl class="pfs-run-info">
        <div><dt>Situação</dt><dd data-pfs="run-state" role="status" aria-live="polite">Em execução</dd></div>
        <div><dt>Tempo Decorrido</dt><dd data-pfs="elapsed">00:00</dd></div>
      </dl>
      <div class="pfs-task-card pfs-hidden" id="pfsTaskCard">
        <div class="pfs-task-step"><span class="pfs-task-step-num" data-pfs="task-step-num">1</span><span class="pfs-task-step-total" data-pfs="task-step-total">de 1</span></div>
        <div class="pfs-task-info"><div class="pfs-task-name" data-pfs="task-name">Iniciando...</div><div class="pfs-task-desc" data-pfs="task-desc"></div></div>
        <div class="pfs-task-spinner"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i></div>
      </div>
      <section class="pfs-messages" aria-label="Atividade em andamento">
        <div class="pfs-activity-panel"><h4>O Que Está Sendo Feito</h4><div class="pfs-active-details" role="status" aria-live="polite" data-pfs="active-detail"></div></div>
        <p class="pfs-contact" data-pfs="contact-status" role="status"></p>
      </section>
      <section class="pfs-warning-panel" id="pfsProgressWarning" hidden role="alert">
        <h4 data-pfs="warning-title">Atenção</h4><p data-pfs="warning-message"></p>
      </section>
      <div class="pfs-task-progress" id="pfsTaskProgress">
        <h4>Progresso da Atividade</h4>
        <div class="pfs-progress-info"><span data-pfs="task-progress-detail">Percentual ainda não disponível</span><span data-pfs="task-progress-percent">Em andamento</span></div>
        <div class="pfs-progress-bar pfs-progress-indeterminate" id="pfsTaskProgressBar" role="progressbar" aria-label="Progresso da tarefa atual" aria-valuemin="0" aria-valuemax="100"><div class="pfs-progress-fill" id="pfsTaskProgressFill"></div></div>
      </div>
      <div class="pfs-progress-wrapper">
        <h4>Avanço das Etapas</h4>
        <div class="pfs-progress-info"><span data-pfs="progress-meta">Etapas ainda não informadas</span><span class="pfs-progress-percent" data-pfs="progress-percent">Em andamento</span></div>
        <div class="pfs-progress-bar" role="progressbar" aria-label="Avanço das etapas do processo; não representa tempo restante" aria-valuemin="0" aria-valuemax="100"><div class="pfs-progress-fill" id="pfsProgressFill"></div></div>
        <div class="pfs-segments" id="pfsSegments"></div>
        <p class="pfs-progress-note">O avanço das etapas não representa uma estimativa do tempo restante.</p>
      </div>
      <p class="pfs-last-completed" data-pfs="last-completed"></p>
      <details id="pfsDiagnostics"><summary>Detalhes da execução</summary><p data-pfs="technical-detail">Nenhum detalhe técnico adicional disponível.</p><div class="pfs-legacy-history" hidden><div class="pfs-log" id="pfsLog"></div><div class="pfs-completed-list" id="pfsCompletedList"></div></div></details>
    </div>
    <div class="pfs-progress-footer">
      <button type="button" class="pfs-btn pfs-btn--cancel" id="pfsCancelBtn" hidden><i class="fas fa-ban" aria-hidden="true"></i><span class="pfs-cancel-label">CANCELAR</span></button>
    </div>
  </div>
</div>
<div class="pfs-overlay" id="pfsStatusOverlay">
  <div class="pfs-box" id="pfsSuccessBox" role="dialog" aria-modal="true" aria-labelledby="pfsSuccessHeaderTitle" tabindex="-1">
    <div class="pfs-header pfs-header--success">
      <div class="pfs-header-icon"><i class="fas fa-check-circle" aria-hidden="true"></i></div>
      <div class="pfs-header-text"><h3 id="pfsSuccessHeaderTitle" data-pfs="success-header-title">Ação Executada</h3><p data-pfs="success-header-sub"></p></div>
      <button type="button" class="pfs-close" id="pfsSuccessClose" aria-label="Fechar"><i class="fas fa-times" aria-hidden="true"></i></button>
    </div>
    <div class="pfs-body">
      <div class="pfs-result-content">
        <div class="pfs-result-icon"><i class="fas fa-check" aria-hidden="true"></i></div>
        <h2 class="pfs-result-title" data-pfs="success-title">Operação Concluída!</h2>
        <p class="pfs-result-message" data-pfs="success-message">Seus dados foram processados com sucesso.</p>
        <div id="pfsDownloadActions" hidden>
          <div class="pfs-download-buttons">
            <button type="button" class="pfs-btn pfs-btn--secondary" data-download="open">Abrir PDF</button>
            <button type="button" class="pfs-btn pfs-btn--secondary" data-download="save-as">Salvar como</button>
            <button type="button" class="pfs-btn pfs-btn--primary" data-download="save">Baixar</button>
          </div>
          <p class="pfs-result-message" data-download="status" role="status" aria-live="polite"></p>
        </div>
        <div class="pfs-detail-panel" id="pfsSuccessDetails" hidden>
          <div class="pfs-file-summary" id="pfsSuccessSummary"></div>
          <div class="pfs-subprocess-list" id="pfsSuccessSubprocesses"></div>
        </div>
      </div>
    </div>
    <div class="pfs-footer"><button type="button" class="pfs-btn pfs-btn--secondary pfs-details-toggle" aria-controls="pfsSuccessDetails" aria-expanded="false">Ver detalhes</button><button type="button" class="pfs-btn pfs-btn--success" id="pfsSuccessOk"><i class="fas fa-check" aria-hidden="true"></i>OK</button></div>
  </div>
  <div class="pfs-box" id="pfsPartialBox" role="dialog" aria-modal="true" aria-labelledby="pfsPartialHeaderTitle" tabindex="-1">
    <div class="pfs-header pfs-header--partial">
      <div class="pfs-header-icon"><i class="fas fa-exclamation-circle" aria-hidden="true"></i></div>
      <div class="pfs-header-text"><h3 id="pfsPartialHeaderTitle" data-pfs="partial-header-title">Ação Executada</h3><p data-pfs="partial-header-sub"></p></div>
      <button type="button" class="pfs-close" id="pfsPartialClose" aria-label="Fechar"><i class="fas fa-times" aria-hidden="true"></i></button>
    </div>
    <div class="pfs-body">
      <div class="pfs-result-content">
        <div class="pfs-result-icon pfs-result-icon--partial"><i class="fas fa-exclamation" aria-hidden="true"></i></div>
        <h2 class="pfs-result-title" data-pfs="partial-title">Operação concluída parcialmente</h2>
        <p class="pfs-result-message" data-pfs="partial-message">Existem ressalvas.</p>
        <div class="pfs-detail-panel" id="pfsPartialDetails" hidden>
          <div class="pfs-file-summary" id="pfsPartialSummary"></div>
          <div class="pfs-subprocess-list" id="pfsPartialSubprocesses"></div>
        </div>
      </div>
    </div>
    <div class="pfs-footer"><button type="button" class="pfs-btn pfs-btn--partial pfs-details-toggle" id="pfsPartialOk" aria-controls="pfsPartialDetails" aria-expanded="false">Ver detalhes</button></div>
  </div>
  <div class="pfs-box" id="pfsErrorBox" role="alertdialog" aria-modal="true" aria-labelledby="pfsErrorHeaderTitle" tabindex="-1">
    <div class="pfs-header pfs-header--error">
      <div class="pfs-header-icon"><i class="fas fa-exclamation-triangle" aria-hidden="true"></i></div>
      <div class="pfs-header-text"><h3 id="pfsErrorHeaderTitle" data-pfs="error-header-title">Ação Executada</h3><p data-pfs="error-header-sub"></p></div>
      <button type="button" class="pfs-close" id="pfsErrorClose" aria-label="Fechar"><i class="fas fa-times" aria-hidden="true"></i></button>
    </div>
    <div class="pfs-body">
      <div class="pfs-result-content">
        <div class="pfs-error-icon"><i class="fas fa-times" aria-hidden="true"></i></div>
        <h2 class="pfs-error-title" data-pfs="error-title">Falha no Processo</h2>
        <p class="pfs-error-message" data-pfs="error-message">Ocorreu um erro durante o processamento.</p>
        <p class="pfs-error-technical" data-pfs="error-technical" aria-label="Informações técnicas do erro" hidden></p>
        <div class="pfs-detail-panel" id="pfsErrorDetails" hidden>
          <div class="pfs-error-details">
            <div class="pfs-error-details-header"><i class="fas fa-bug" aria-hidden="true"></i>Detalhes do Erro</div>
            <div class="pfs-error-log" id="pfsErrorLog"></div>
          </div>
          <div class="pfs-solution" id="pfsSolution">
            <div class="pfs-solution-title"><i class="fas fa-lightbulb" aria-hidden="true"></i>Como Resolver</div>
            <p class="pfs-solution-text" data-pfs="error-solution">Verifique os dados informados e tente novamente.</p>
            <a class="pfs-sp-action-btn pfs-hidden" data-pfs="error-solution-link"></a>
          </div>
          <button type="button" class="pfs-download-report" id="pfsDownloadReport">Baixar relatório de erro</button>
        </div>
      </div>
    </div>
    <div class="pfs-footer"><button type="button" class="pfs-btn pfs-btn--error pfs-details-toggle" id="pfsErrorOk" aria-controls="pfsErrorDetails" aria-expanded="false">Ver detalhes</button></div>
  </div>
</div>
<div class="pfs-overlay" id="pfsConfirmOverlay">
  <div class="pfs-box pfs-confirm-box" id="pfsConfirmBox" role="alertdialog" aria-modal="true" aria-labelledby="pfsConfirmTitle" aria-describedby="pfsConfirmMessage" tabindex="-1">
    <div class="pfs-header pfs-header--progress">
      <div class="pfs-header-text"><span>Confirmação</span></div>
      <button type="button" class="pfs-close" id="pfsConfirmClose" aria-label="Fechar"><i class="fas fa-times" aria-hidden="true"></i></button>
    </div>
    <div class="pfs-body pfs-confirm-body">
      <div class="pfs-confirm-heading">
        <div class="pfs-header-icon" id="pfsConfirmIcon"><i class="fas fa-question-circle" aria-hidden="true"></i></div>
        <h2 id="pfsConfirmTitle" data-pfs="confirm-title">Confirmar Ação</h2>
      </div>
      <p class="pfs-confirm-message" id="pfsConfirmMessage" data-pfs="confirm-message"></p>
      <p class="pfs-confirm-warning" data-pfs="confirm-warning"></p>
      <p class="pfs-confirm-prompt" data-pfs="confirm-prompt">Deseja continuar?</p>
      <div class="pfs-confirm-input-wrap" id="pfsConfirmInputWrap">
        <label class="pfs-credential-field"><span data-pfs="confirm-input-label"></span><input type="text" class="pfs-confirm-input" id="pfsConfirmInput" maxlength="200"></label>
      </div>
    </div>
    <div class="pfs-footer">
      <button type="button" class="pfs-btn pfs-btn--secondary" id="pfsConfirmCancel"><span data-pfs="confirm-cancel-label">Cancelar</span></button>
      <button type="button" class="pfs-btn pfs-btn--primary" id="pfsConfirmOk"><span data-pfs="confirm-confirm-label">Continuar</span></button>
    </div>
  </div>
</div>
<div class="pfs-overlay" id="pfsCredentialOverlay">
  <div class="pfs-box pfs-confirm-box" id="pfsCredentialBox" role="dialog" aria-modal="true" aria-labelledby="pfsCredentialTitle" tabindex="-1">
    <div class="pfs-header" id="pfsCredentialHeader">
      <div class="pfs-header-icon" id="pfsCredentialHeaderIcon"><i class="fas fa-user-tie" aria-hidden="true"></i></div>
      <div class="pfs-header-text"><h3 id="pfsCredentialTitle" data-pfs="credential-title">Confirmação de Credencial</h3></div>
      <button type="button" class="pfs-close" id="pfsCredentialClose" aria-label="Fechar"><i class="fas fa-times" aria-hidden="true"></i></button>
    </div>
    <form class="pfs-body pfs-credential-body" id="pfsCredentialAuthorized" method="post" novalidate>
      <input type="text" id="pfsCredentialUsername" name="username" autocomplete="username" aria-label="Usuário" hidden>
      <div class="pfs-credential-icon-area" id="pfsCredentialIconArea"><i class="fas fa-lock" aria-hidden="true"></i></div>
      <p class="pfs-credential-restricted-label" id="pfsCredentialRestrictedLabel">Ação Restrita!</p>
      <p class="pfs-credential-message" data-pfs="credential-message"></p>
      <div class="pfs-credential-field">
        <label for="pfsCredentialPassword" data-pfs="credential-label">Senha</label>
        <input type="password" class="pfs-credential-input" id="pfsCredentialPassword" name="password" autocomplete="current-password">
        <p class="pfs-credential-error" id="pfsCredentialErrorInline" role="alert"></p>
      </div>
    </form>
    <div class="pfs-footer" id="pfsCredentialFooter">
      <button type="button" class="pfs-btn pfs-btn--secondary" id="pfsCredentialCancel"><span data-pfs="credential-cancel-label">Cancelar</span></button>
    <button type="submit" form="pfsCredentialAuthorized" class="pfs-btn" id="pfsCredentialOk"><span data-pfs="credential-confirm-label">Confirmar</span></button>
    </div>
  </div>
</div>`;

    /*
     * Um <dialog> aberto com showModal() fica na top layer: um overlay no body
     * ficaria atrás dele. O componente acompanha o diálogo aberto mais recente e
     * volta ao body quando ele fecha — inclusive se o diálogo for removido junto.
     */
    let hostComponente = null;
    function acompanharTopLayer(node) {
        const posicionar = () => {
            const destino = [...document.querySelectorAll('dialog[open]')].filter(d => !node.contains(d)).at(-1) || document.body;
            if (destino && node.parentNode !== destino) destino.appendChild(node);
        };
        new MutationObserver(posicionar).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });
        posicionar();
        return posicionar;
    }
    let posicionarComponente = () => {};
    function garantirComponente() {
        if (hostComponente) { posicionarComponente(); return true; }
        if (!document.body) return false;
        hostComponente = document.createElement('div');
        hostComponente.id = 'pfsComponente';
        hostComponente.innerHTML = COMPONENTE;
        document.body.appendChild(hostComponente);
        posicionarComponente = acompanharTopLayer(hostComponente);
        return true;
    }
    if (!garantirComponente()) document.addEventListener('DOMContentLoaded', garantirComponente, { once: true });

    /* Foco: o modal aberto recebe o foco e o devolve ao fechar. */
    const focoAnterior = new WeakMap();
    function abrirComFoco(box, alvo) {
        if (!focoAnterior.has(box)) focoAnterior.set(box, document.activeElement);
        setTimeout(() => { if (box.classList.contains('pfs-active')) (alvo || box).focus?.({ preventScroll: true }); }, 30);
    }
    function devolverFoco(box) {
        const anterior = focoAnterior.get(box);
        focoAnterior.delete(box);
        if (anterior && anterior.isConnected && typeof anterior.focus === 'function') anterior.focus({ preventScroll: true });
    }

    /* ============================================================
       ProcessFeedbackSystem — Overlay de Progresso em Tempo Real
       ============================================================ */
    class ProcessFeedbackSystem {
        constructor(config = {}) {
            this.config = config;
            this.tasks = [];
            this.currentTaskIndex = -1;
            this._percent = 0;
            this._startTime = null;
            this._activityTimer = null;
            this._lastActivity = Date.now();
            this._bound = false;
            this._eventSource = null;
            this._history = []; this._historyDropped = 0; this._followLog = true;
            this._lastContact = Date.now(); this._completedCount = 0;
        }

        /* ── Bind ao DOM do componente ── */
        _bind() {
            if (this._bound) return;
            garantirComponente();
            this.overlay = q('#pfsProgressOverlay');
            if (!this.overlay) { console.error('[PFS] componente de feedback não disponível na página'); return; }
            this.box = q('#pfsProgressBox');
            this.taskCard = q('#pfsTaskCard');
            this.completedList = q('#pfsCompletedList');
            this.logEl = q('#pfsLog');
            this.cancelBtn = q('#pfsCancelBtn');
            this.progressFill = q('#pfsProgressFill');
            this.segmentsEl = q('#pfsSegments');
            /* O componente é compartilhado: os botões falam com o processo corrente. */
            if (!this.cancelBtn.dataset.pfsBound) {
                this.cancelBtn.dataset.pfsBound = '1';
                this.cancelBtn.addEventListener('click', async () => {
                    const current = _progressSystem;
                    if (!current || current._cancelPending || current._finalizado) return;
                    const accepted = await _confirmSystem.confirmar({title:'Solicitar cancelamento?',
                        message:'O servidor interromperá o processamento no próximo ponto seguro. Saídas já concluídas podem ser preservadas.',
                        confirmLabel:'Solicitar cancelamento', cancelLabel:'Continuar execução', prompt:'', danger:true});
                    if (accepted && _progressSystem === current) current.cancelar();
                });
                q('#pfsReopen')?.addEventListener('click', () => _progressSystem?.reabrir());
                q('#pfsProgressClose')?.addEventListener('click', () => {
                    if (_progressSystem?._finalizado) _progressSystem.fechar();
                    else _progressSystem?.ocultar();
                });
                this.box.addEventListener('keydown', e => {
                    if (e.key === 'Escape' && !q('#pfsConfirmOverlay.pfs-active')) { _progressSystem?.ocultar(); return; }
                    if (e.key !== 'Tab' || !this.overlay.classList.contains('pfs-active')) return;
                    const nodes = [...this.box.querySelectorAll('button, summary, [tabindex="0"]')].filter(n => !n.disabled && n.getClientRects().length);
                    if (e.shiftKey && document.activeElement === nodes[0]) { e.preventDefault(); nodes.at(-1)?.focus(); }
                    else if (!e.shiftKey && document.activeElement === nodes.at(-1)) { e.preventDefault(); nodes[0]?.focus(); }
                });
            }
            this._bound = true;
        }

        /* ── Abrir overlay com tarefas ── */
        iniciar(title, subtitle, tasks) {
            this._bind();
            this._stop();
            this._sicard = null;
            this._progressoExterno = false;
            this._taskMeasure = null;
            this._workflow = null;
            this._hierarchyNodes = new Map();
            q('#pfsHierarchy').replaceChildren();
            q('#pfsHierarchy').hidden = true;
            q('#pfsReopen').hidden = true;
            this.box.classList.remove('pfs-has-hierarchy');
            _statusSystem.fechar();
            this._startTime = Date.now();
            this._actionTitle = title || 'Processando';
            this.tasks = (tasks || []).map(t => ({
                name: typeof t === 'string' ? t : t.name,
                desc: typeof t === 'string' ? '' : (t.description || ''),
                weight: typeof t === 'string' ? 1 : (t.weight || 1),
                completed: false
            }));
            this.currentTaskIndex = -1;
            this._percent = 0;

            /* Reset UI */
            pfsText('progress-title', 'Acompanhamento do processamento');
            this._tituloFluxo(title || 'Processamento');
            q('#pfsDiagnostics').open = false;
            pfsText('technical-detail', 'Nenhum detalhe técnico adicional disponível.');
            const autoSub = subtitle || (this.tasks.length > 0 ? this.tasks[0].name : 'Iniciando processo...');
            pfsText('progress-current-task', autoSub);
            this.completedList.innerHTML = '';
            this.logEl.innerHTML = '';
            this._history = []; this._historyDropped = 0; this._followLog = true; this._completedCount = 0;
            clearTimeout(this._summaryTimer); this._summaryTimer = null; this._summary = null;
            this._cancelPending = false; this._finalizado = false;
            this._estadoFinal = '';
            q('#pfsProgressWarning').hidden = true;
            pfsText('warning-message', ''); pfsText('last-completed', ''); pfsText('contact-status', '');
            pfsText('current-summary', autoSub);
            pfsText('active-detail', '');
            this.resumo(autoSub);
            this.progressFill.style.width = '0%';
            this._barra(this.tasks.length ? 0 : null);
            this.progressoTarefa(null);
            pfsText('progress-meta', this.tasks.length ? `0 de ${this.tasks.length} etapas concluídas` : 'Etapas ainda não informadas');

            /* Task card */
            if (this.tasks.length > 0) {
                this.taskCard.classList.remove('pfs-hidden');
                pfsText('task-step-num', '1');
                pfsText('task-step-total', `de ${this.tasks.length}`);
                pfsText('task-name', this.tasks[0].name);
                pfsText('task-desc', this.tasks[0].desc);
            } else {
                this.taskCard.classList.add('pfs-hidden');
            }

            /* Segments */
            this.segmentsEl.innerHTML = '';
            this.tasks.forEach(() => {
                const s = document.createElement('div');
                s.className = 'pfs-segment';
                this.segmentsEl.appendChild(s);
            });

            /* Cancel */
            this.cancelBtn.hidden = !this.config.onCancel;
            const lbl = this.cancelBtn.querySelector('.pfs-cancel-label');
            if (lbl) lbl.textContent = this.config.cancelButtonLabel || 'CANCELAR';
            this.cancelBtn.disabled = false;

            /* Show */
            this.box.classList.add('pfs-active');
            this.overlay.classList.add('pfs-active');
            abrirComFoco(this.box);
            this._startActivityMonitor();
            this.log(`${title || 'Processo'} iniciado`, 'info');
            pfsText('active-detail', '');
        }

        /* ── Tarefa atual ── */
        tarefaAtual(taskName, description, taskId, eventTime) {
            if (_progressSystem && _progressSystem !== this) return;
            this._bind(); this._touch();
            let idx = this.tasks.findIndex(t => taskId != null ? t.id === taskId : t.name === taskName);
            if (idx === -1) {
                this.tasks.push({ id: taskId, name: taskName, desc: description || '', weight: 1, completed: false });
                idx = this.tasks.length - 1;
                const s = document.createElement('div'); s.className = 'pfs-segment';
                this.segmentsEl.appendChild(s);
                if (this.tasks.length > 250) { this.tasks.shift(); this.segmentsEl.firstElementChild?.remove(); idx--; }
                pfsText('task-step-total', `de ${this.tasks.length}`);
            }
            if (this.currentTaskIndex !== idx) { this.progressoTarefa(null); pfsText('active-detail', ''); }
            this.currentTaskIndex = idx;
            pfsText('progress-current-task', taskName);
            pfsText('task-step-num', String(idx + 1));
            pfsText('task-step-total', `de ${this.tasks.length}`);
            pfsText('task-name', taskName);
            pfsText('task-desc', description || this.tasks[idx].desc);
            this.resumo(taskName);
            if (description) pfsText('active-detail', description);
            pfsText('progress-meta', `Tarefa ${idx + 1} de ${this.tasks.length}`);
            this.taskCard.classList.remove('pfs-hidden');
            this.taskCard.classList.remove('pfs-task-card-enter');
            void this.taskCard.offsetWidth;
            this.taskCard.classList.add('pfs-task-card-enter');

            const segs = this.segmentsEl.children;
            for (let i = 0; i < segs.length; i++) segs[i].classList.remove('pfs-segment--active');
            if (segs[idx] && !this.tasks[idx].completed) segs[idx].classList.add('pfs-segment--active');

            this.log(`▸ ${taskName}`, 'task-start', eventTime);
        }

        /* ── Descrição da tarefa atual (detalhe que muda sem trocar de tarefa) ── */
        detalhe(description) {
            if (_progressSystem && _progressSystem !== this) return;
            this._touch();
            pfsText('task-desc', description || '');
            if (description) pfsText('active-detail', description);
        }

        /* ── Etapa ── */
        etapa(message) { if (_progressSystem && _progressSystem !== this) return; this._touch(); this.log(message, 'step'); }

        /* ── Concluir tarefa ── */
        concluirTarefa(taskName, message, taskId, eventTime, silent = false) {
            if (_progressSystem && _progressSystem !== this) return;
            this._touch();
            const idx = this.tasks.findIndex(t => taskId != null ? t.id === taskId : t.name === taskName);
            if (idx >= 0) {
                if (this.tasks[idx].completed) return;
                this.tasks[idx].completed = true;
                if(idx === this.currentTaskIndex) pfsText('active-detail', '');
                const seg = this.segmentsEl.children[idx];
                if (seg) { seg.classList.remove('pfs-segment--active'); seg.classList.add('pfs-segment--completed'); }
            }

            const item = document.createElement('div');
            item.className = 'pfs-completed-item';
            item.innerHTML = `
                <span class="pfs-completed-check"><i class="fas fa-check-circle" aria-hidden="true"></i></span>
                <span class="pfs-completed-name">${esc(taskName)}</span>
                <span class="pfs-completed-msg">${esc(message || 'Concluído')}</span>`;
            this.completedList.appendChild(item);
            while (this.completedList.children.length > 100) this.completedList.firstElementChild.remove();
            pfsText('completed-count', ++this._completedCount);
            pfsText('last-completed', `Última etapa concluída: ${taskName}.`);

            /* Auto-progress */
            const totalW = this.tasks.reduce((s, t) => s + t.weight, 0);
            const doneW = this.tasks.filter(t => t.completed).reduce((s, t) => s + t.weight, 0);
            if (totalW > 0 && !this._progressoExterno) this.progresso(Math.round((doneW / totalW) * 100));
            if (idx === this.currentTaskIndex) this.progressoTarefa(null);

            if (!silent) this.log(`✓ ${taskName}: ${message || 'Concluído'}`, 'success', eventTime);
        }

        /* ── Progresso ── */
        progresso(percent) {
            if (_progressSystem && _progressSystem !== this) return;
            if (this._percent !== Math.round(Number(percent))) this._touch();
            this._percent = Math.min(100, Math.max(0, Math.round(Number(percent) || 0)));
            if (this.progressFill) this.progressFill.style.width = this._percent + '%';
            this._barra(this._percent);
        }
        _barra(pct) {
            pfsText('progress-percent', pct === null ? 'Em andamento' : pct + '%');
            const bar = q('#pfsProgressFill')?.parentElement;
            if (!bar) return;
            bar.classList.toggle('pfs-progress-indeterminate', pct === null);
            if (pct === null) { bar.removeAttribute('aria-valuenow'); this.progressFill.style.width = ''; }
            else bar.setAttribute('aria-valuenow', String(pct));
        }

        /* A barra individual usa somente medidas recebidas; ausência é indeterminada. */
        progressoTarefa(percent, feitas, total, unidade) {
            if (_progressSystem && _progressSystem !== this) return;
            const assinatura = JSON.stringify([percent, feitas, total, unidade]);
            if (assinatura !== this._taskMeasure) { this._touch(); this._taskMeasure = assinatura; }
            const bar=q('#pfsTaskProgressBar'), fill=q('#pfsTaskProgressFill');
            if(!bar)return;
            const measured=typeof percent==='number' && Number.isFinite(percent);
            const pct=measured?Math.min(100,Math.max(0,percent)):null;
            bar.setAttribute('aria-label', 'Progresso da tarefa atual');
            bar.classList.toggle('pfs-progress-indeterminate',pct===null);
            if(pct!==null){bar.setAttribute('aria-valuenow',String(pct));fill.style.width=pct+'%';}
            else{bar.removeAttribute('aria-valuenow');fill.style.width='';}
            pfsText('task-progress-percent',pct!==null?`${Math.round(pct)}%`:'Em andamento');
            pfsText('task-progress-detail',Number.isFinite(feitas)&&Number.isFinite(total)&&total>0
                ?`${feitas.toLocaleString('pt-BR')} de ${total.toLocaleString('pt-BR')} ${unidade||'itens'}`
                :measured?'Progresso informado para esta atividade':'Percentual desta atividade ainda não disponível');
        }

        /* ── Log ── */
        log(message, type, eventTime, activity = true, publico = true) {
            if (_progressSystem && _progressSystem !== this) return;
            if (activity) this._touch();
            if (!this.logEl || message == null || message === '') return;
            const icons = {
                'task-start': '<div class="pfs-log-spinner"></div>',
                step: '<i class="fas fa-chevron-right"></i>',
                success: '<i class="fas fa-check"></i>',
                error: '<i class="fas fa-times"></i>',
                warning: '<i class="fas fa-exclamation-triangle"></i>',
                info: '<i class="fas fa-info-circle"></i>'
            };
            /* Só a tarefa corrente gira. */
            if (type === 'task-start') this.logEl.querySelectorAll('.pfs-log-spinner').forEach(s => { s.outerHTML = '<i class="fas fa-chevron-right"></i>'; });
            const em = eventTime || new Date().toISOString();
            const parsed = new Date(em);
            const hora = Number.isNaN(parsed.getTime()) ? String(em) : parsed.toLocaleTimeString('pt-BR');
            this._history.push({ em, tipo: type, mensagem: String(message) });
            if (publico && (type === 'step' || type === 'info')) {
                pfsText('active-detail', message);
            }
            if (publico && (type === 'warning' || type === 'error')) {
                const aviso = q('#pfsProgressWarning');
                aviso.hidden = false; aviso.classList.toggle('pfs-warning-error', type === 'error');
                pfsText('warning-title', type === 'error' ? 'Problema Identificado' : 'Atenção');
                pfsText('warning-message', message);
            }
            if (this._history.length > 5000) { this._history.shift(); this._historyDropped++; }
            pfsText('history-note', `Últimas 250 mensagens na tela; ${this._history.length} disponíveis para baixar.${this._historyDropped ? ` ${this._historyDropped} mensagens anteriores saíram da retenção local.` : ''}`);
            const entry = document.createElement('div');
            entry.className = `pfs-log-entry pfs-log-entry--${icons[type] ? type : 'step'}`;
            entry.innerHTML = `<span class="pfs-log-time">${esc(hora)}</span><span class="pfs-log-icon" aria-hidden="true">${icons[type] || icons.step}</span><span class="pfs-log-msg">${esc(message)}</span>`;
            this.logEl.appendChild(entry);
            while (this.logEl.children.length > 250) this.logEl.firstElementChild.remove();
            if (this._followLog) this.logEl.scrollTop = this.logEl.scrollHeight;
        }

        resumo(texto) {
            if (_progressSystem && _progressSystem !== this) return;
            if (this._summary === texto) return;
            this._summary = texto;
            if (this._summaryTimer) return;
            this._summaryTimer = setTimeout(() => { pfsText('current-summary', this._summary); this._summaryTimer = null; }, 500);
        }
        baixarHistorico() {
            const blob = new Blob([JSON.stringify({ aviso: 'Histórico recebido por este navegador; pode conter lacunas de transmissão e retenção.', descartados_localmente: this._historyDropped, eventos: this._history }, null, 2)], { type: 'application/json;charset=utf-8' });
            const url = URL.createObjectURL(blob), a = document.createElement('a');
            a.href = url; a.download = SicardNomeArquivo.gerar('SICARD', `historico ${Date.now()}`, 'json'); a.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }

        /* ── SSE (EventSource) — do V2 ── */
        startSSE(url, opts) {
            this._bind();
            opts = opts || {};
            this.iniciar(opts.title || 'Processando', opts.subtitle || 'Conectando...', opts.tasks || []);
            const es = new EventSource(url, { withCredentials: true });
            this._eventSource = es;
            es.onmessage = (ev) => { try { this._handleEvent(JSON.parse(ev.data)); } catch { this.log(ev.data, 'step'); } };
            es.onerror = () => { es.close(); this._eventSource = null; };
            return es;
        }

        /* ── NDJSON stream — do V2 ── */
        async connectStream(fetchFn, opts) {
            this._bind();
            opts = opts || {};
            this.iniciar(opts.title || 'Processando', opts.subtitle || 'Conectando...', opts.tasks || []);
            try {
                const resp = await fetchFn();
                if (_progressSystem && _progressSystem !== this) { await resp.body?.cancel(); return; }
                if (!resp.ok) {
                    let ed; try { ed = await resp.json(); } catch { ed = { detail: await resp.text() }; }
                    this.erro(ed); return;
                }
                const reader = resp.body.getReader(), dec = new TextDecoder();
                this._reader = reader;
                let buf = '';
                while (true) {
                    const { done, value } = await reader.read();
                    if (done) break;
                    buf += dec.decode(value, { stream: true });
                    const lines = buf.split('\n'); buf = lines.pop();
                    for (const ln of lines) { const t = ln.trim().replace(/^data:\s*/, ''); if (!t) continue; try { this._handleEvent(JSON.parse(t)); } catch { this.log(t, 'step'); } }
                }
                if (buf.trim()) { try { this._handleEvent(JSON.parse(buf.trim().replace(/^data:\s*/, ''))); } catch { /* noop */ } }
            } catch (err) { this.erro({ detail: err.message || 'Erro de conexão' }); }
        }

        /* ── Event router ── */
        _handleEvent(ev) {
            if (this._finalizado || (_progressSystem && _progressSystem !== this)) return;
            this._lastContact = Date.now();
            const type = ev.type || ev.event || '';
            switch (type) {
                case 'task': this.tarefaAtual(ev.name || ev.task || '', ev.description || ''); break;
                case 'log': case 'step': this.log(ev.message || ev.msg || '', ev.level || 'step', ev.em || ev.timestamp); break;
                case 'progress': this.progresso(ev.percent ?? ev.pct ?? ev.progress ?? 0); break;
                case 'task_complete': case 'task-complete': this.concluirTarefa(ev.name || ev.task || '', ev.message || ''); break;
                case 'done': case 'success': this.sucesso(ev.data || ev); break;
                case 'partial': this.sucesso({ ...(ev.data || ev), _status: 'partial' }); break;
                case 'error': this.erro(ev.data || ev); break;
                default: if (ev.message || ev.msg) this.log(ev.message || ev.msg, ev.level || 'info');
            }
        }

        /* ── Sucesso → delega ao StatusFeedbackSystem ── */
        sucesso(data) {
            const corrente = !_progressSystem || _progressSystem === this;
            if (this._finalizado || (!corrente && !this._compacto)) return;
            const confirmado = this._sicard?.snapshot?.status;
            if (['erro', 'interrompido'].includes(confirmado)) { this.erro(data); return; }
            if (confirmado === 'cancelado') { this.confirmarCancelamento(); return; }
            if (confirmado === 'parcial') data = { ...(data || {}), _status: 'partial' };
            this._finalizado = true;
            this._estadoFinal = data && data._status === 'partial' ? 'Concluído com ressalvas' : 'Concluído';
            if (corrente) this._atualizarAcompanhamento();
            this._stop();
            const elapsed = this._elapsed();
            if (corrente) {
                if (data?._status !== 'partial') {
                    this.progresso(100);
                    this.progressoTarefa(100);
                }
                this.log(data && data._status === 'partial' ? 'Processo concluído com ressalvas.' : 'Processo concluído com sucesso!', data && data._status === 'partial' ? 'warning' : 'success');
            }
            this._fecharSeCorrente();
            if (data && data._status === 'partial') _statusSystem.mostrarParcial({ actionTitle: this._actionTitle, ...data, _elapsed: elapsed });
            else _statusSystem.mostrarSucesso({ actionTitle: this._actionTitle, ...data, _elapsed: elapsed });
            if (this.config.onSuccess) this.config.onSuccess(data);
        }

        /* ── Erro → delega ao StatusFeedbackSystem ── */
        erro(data) {
            const corrente = !_progressSystem || _progressSystem === this;
            if (this._finalizado || (!corrente && !this._compacto)) return;
            this._finalizado = true;
            this._estadoFinal = 'Interrompido por erro';
            if (corrente) {
                this.diagnosticoTecnico(data?.diagnostico_tecnico || data?.errors || data?.details);
                this._atualizarAcompanhamento();
            }
            this._stop();
            const elapsed = this._elapsed();
            if (corrente) this.log('Erro no processo!', 'error');
            if (corrente && this.currentTaskIndex >= 0) {
                const seg = this.segmentsEl.children[this.currentTaskIndex];
                if (seg) { seg.classList.remove('pfs-segment--active'); seg.classList.add('pfs-segment--error'); }
            }
            this._fecharSeCorrente();
            _statusSystem.mostrarErro({ actionTitle: this._actionTitle, ...(typeof data === 'string' ? { message: data } : data), _elapsed: elapsed });
            if (this.config.onError) this.config.onError(data);
        }

        /* ── Cancelar ── */
        async cancelar() {
            if (this._finalizado || this._cancelPending || !this.config.onCancel) return;
            this._cancelPending = true; this.cancelBtn.disabled = true;
            this._atualizarAcompanhamento();
            this.cancelBtn.querySelector('.pfs-cancel-label').textContent = 'CANCELAMENTO SOLICITADO';
            const msg = 'Cancelamento solicitado; aguardando confirmação do servidor em um ponto seguro.';
            this.log(msg, 'warning'); this.resumo(msg);
            try { await this.config.onCancel(); }
            catch (error) {
                if (this._finalizado) return;
                this._cancelPending = false; this.cancelBtn.disabled = false;
                this._atualizarAcompanhamento();
                this.cancelBtn.querySelector('.pfs-cancel-label').textContent = 'TENTAR CANCELAR';
                const falha = `Não foi possível confirmar o cancelamento: ${error.message}. O acompanhamento continua.`;
                this.log(falha, 'warning', null, false); this.resumo(falha);
            }
        }
        confirmarCancelamento(message) {
            if (this._finalizado || (_progressSystem && _progressSystem !== this)) return;
            this._finalizado = true; this._cancelPending = false; this._stop();
            this._estadoFinal = 'Cancelado'; this._atualizarAcompanhamento();
            this.log(message || 'Cancelamento confirmado pelo servidor.', 'warning');
            this.resumo(message || 'Processamento cancelado pelo servidor.');
            this.cancelBtn.hidden = true;
            this._fecharSeCorrente();
            _statusSystem.mostrarParcial({ actionTitle: this._actionTitle, title: 'Processamento cancelado',
                message: message || 'Cancelamento confirmado pelo servidor.', _elapsed: this._elapsed() });
        }

        /* ── Fechar ── */
        fechar() {
            if (this._finalizado) this._stop();
            this.ocultar();
            if (this._finalizado) {
                this._encerrarMinimizado();
                if (_progressSystem === this) q('#pfsReopen').hidden = true;
            }
        }
        reabrir() {
            if (_progressSystem !== this || this._finalizado) return;
            if (this._compacto) return;
            _statusSystem.fechar();
            q('#pfsReopen').hidden = true;
            this.overlay.classList.add('pfs-active'); this.box.classList.add('pfs-active');
            abrirComFoco(this.box);
        }

        minimizar(texto) {
            if (this._finalizado) return;
            if (!this._compacto) {
                this._compacto = document.createElement('div');
                this._compacto.className = 'pfs-reopen pfs-compacto';
                this._compacto.setAttribute('role', 'status');
                document.body.appendChild(this._compacto);
                if (_progressSystem === this) {
                    this.ocultar();
                    q('#pfsReopen').hidden = true;
                }
            }
            this._compacto.textContent = texto;
        }

        _encerrarMinimizado() {
            this._compacto?.remove();
            this._compacto = null;
        }

        _tituloFluxo(nome) {
            pfsText('flow-title', nome);
            const icon = /territori|espacia|camada|extra[çc]|geometr|municip/i.test(nome) ? 'fa-layer-group'
                : /arquivo|pacote|import|export/i.test(nome) ? 'fa-file-alt'
                : /an[aá]li|c[aá]lcul|indicador/i.test(nome) ? 'fa-chart-bar' : 'fa-cogs';
            q('#pfsFlowTitle i').className = `fas ${icon}`;
        }

        /* Uma frase por responsabilidade; medidas nunca são estimadas pelo tempo. */
        _fraseProgresso(entity, kind, children) {
            if (!entity) return kind === 'task' ? 'Aguardando a definição da etapa atual.' : 'Aguardando informação sobre a atividade atual.';
            const name = String(entity.nome || 'processamento').replace(/[.!?]+$/, '');
            const state = {concluido:'concluído', erro:'encerrado com erro', parcial:'encerrado parcialmente',
                cancelado:'cancelado', interrompido:'interrompido', nao_executado:'não executado',
                pendente:'aguardando início'}[entity.estado];
            const verbs = {Preparar:'Preparando',Analisar:'Analisando',Ler:'Lendo',Validar:'Validando',
                Cruzar:'Cruzando',Consolidar:'Consolidando',Gerar:'Gerando',Montar:'Montando',
                Gravar:'Gravando',Calcular:'Calculando',Processar:'Processando',Executar:'Executando',
                Extrair:'Extraindo',Importar:'Importando',Exportar:'Exportando',Recortar:'Recortando',
                Salvar:'Salvando',Carregar:'Carregando',Verificar:'Verificando'};
            const first = name.split(' ')[0];
            let action = verbs[first] ? verbs[first] + name.slice(first.length)
                : /^Extração de /i.test(name) ? name.replace(/^Extração de /i, 'Extraindo ')
                : /(?:ando|endo|indo)\b/.test(first) ? name : `Executando ${name}`;
            let measure = '';
            if (kind === 'operation' && Number.isFinite(entity.feitas) && entity.total > 0) {
                measure = `${entity.feitas}/${entity.total} ${entity.unidade || 'itens'}`;
            } else if (children?.length) {
                measure = `${children.filter(e => e.estado === 'concluido').length}/${children.length} ${kind === 'task' ? 'operações concluídas' : 'etapas concluídas'}`;
            }
            if (kind === 'workflow' && this._cancelPending && !state)
                return 'Aguardando a confirmação do cancelamento do processamento.';
            if (!state && kind === 'workflow' && /^Extração de /i.test(name) && children?.length) {
                return `Extraindo ${children.filter(e => e.estado === 'concluido').length}/${children.length} de ${name.replace(/^Extração de /i, '')}.`;
            }
            if (state) action = `Processamento de ${name.charAt(0).toLowerCase() + name.slice(1)} ${state}`;
            return `${action}${measure ? ` com ${measure}` : ''}.`;
        }

        diagnosticoTecnico(value) {
            // Apenas o campo explícito de diagnóstico; logs e frases públicas não alimentam este painel.
            const values = (Array.isArray(value) ? value : [value]).filter(v => typeof v === 'string' && v.trim());
            const publicMessages = [...q('#pfsHierarchy').querySelectorAll('.pfs-level-message')].map(n => n.textContent.trim());
            const extra = [...new Set(values.map(v => v.trim()))].filter(v => !publicMessages.includes(v));
            pfsText('technical-detail', extra.join('\n') || 'Nenhum detalhe técnico adicional disponível.');
        }

        renderWorkflow(workflow, structured = true) {
            if (structured) this._workflow = workflow;
            this._tituloFluxo(workflow.nome || this._actionTitle);
            const root = q('#pfsHierarchy');
            root.hidden = false;
            this.box.classList.add('pfs-has-hierarchy');
            const tasks = (workflow.tasks || []).filter(t => t.workflow_id === workflow.id);
            const active = items => items.findLast(e => ['executando','running'].includes(e.estado)) ||
                items.find(e => ['erro','parcial','cancelado','interrompido'].includes(e.estado)) ||
                items.find(e => e.estado === 'pendente') || items.at(-1);
            const task = active(tasks);
            const operations = (task?.operations || []).filter(o => o.task_id === task.id);
            const op = active(operations);
            const rows = [[op,'operation',null],[task,'task',structured ? operations : null],[workflow,'workflow',tasks]];
            for (const [entity, kind, children] of rows) {
                let node = root.querySelector(`[data-level="${kind}"]`);
                if (!node) {
                    node = document.createElement('section');
                    node.className = 'pfs-level'; node.dataset.level = kind;
                    node.innerHTML = '<div class="pfs-level-line"><span class="pfs-level-message"></span><span class="pfs-level-percent"></span></div><div class="pfs-progress-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"><div class="pfs-progress-fill"></div></div>';
                    root.appendChild(node);
                }
                node.dataset.state = entity?.estado || 'pendente';
                const message = this._fraseProgresso(entity, kind, children);
                const text = node.querySelector('.pfs-level-message');
                text.textContent = message; text.title = message;
                const bar = node.querySelector('[role="progressbar"]');
                const pct = Number.isFinite(entity?.percentual) ? Math.min(100, Math.max(0, entity.percentual)) : null;
                node.querySelector('.pfs-level-percent').textContent = pct === null ? '—' : `${Math.round(pct)}%`;
                bar.setAttribute('aria-label', message);
                bar.classList.toggle('pfs-progress-indeterminate', pct === null && ['executando','running'].includes(entity?.estado));
                if (pct === null) bar.removeAttribute('aria-valuenow');
                else bar.setAttribute('aria-valuenow', String(pct));
                bar.firstElementChild.style.width = pct === null ? (bar.classList.contains('pfs-progress-indeterminate') ? '' : '0%') : `${pct}%`;
            }
        }

        _renderLegacy() {
            if (this._workflow || !this.box || (_progressSystem && _progressSystem !== this)) return;
            const measurement = this._taskMeasure ? JSON.parse(this._taskMeasure) : [];
            const state = this._finalizado ? (this._estadoFinal === 'Cancelado' ? 'cancelado' :
                /erro/i.test(this._estadoFinal) ? 'erro' : /ressalvas/i.test(this._estadoFinal) ? 'parcial' : 'concluido') : 'executando';
            const tasks = this.tasks.map((t, i) => ({
                id: String(i), workflow_id:'legacy', nome:t.name,
                estado:t.completed ? 'concluido' : i === this.currentTaskIndex ? state : 'pendente',
                percentual:t.completed ? 100 : i === this.currentTaskIndex ? measurement[0] : null,
                operations:i === this.currentTaskIndex ? [{
                    id:'current', task_id:String(i), nome:q('[data-pfs="active-detail"]').textContent || t.desc || 'atividade atual',
                    estado:t.completed ? 'concluido' : state, percentual:measurement[0],
                    feitas:measurement[1], total:measurement[2], unidade:measurement[3]
                }] : []
            }));
            const value = q('#pfsProgressFill').parentElement.getAttribute('aria-valuenow');
            this.renderWorkflow({id:'legacy',nome:this._actionTitle,estado:state,
                percentual:value === null ? null : Number(value),tasks}, false);
        }
        /* Ocultar não encerra o acompanhamento ou o cancelamento em curso. */
        ocultar() {
            if (this.overlay && this.box.classList.contains('pfs-active')) {
                this.overlay.classList.remove('pfs-active'); this.box.classList.remove('pfs-active');
                devolverFoco(this.box);
                if (_progressSystem === this) q('#pfsReopen').hidden = false;
            }
        }
        /* Um processo que terminou não fecha o overlay de outro que já começou. */
        _fecharSeCorrente() { if (!_progressSystem || _progressSystem === this) this.fechar(); else this._encerrarMinimizado(); }

        /* ── Internals ── */
        _touch() {
            this._lastActivity = Date.now();
            if (!this._legacyRenderQueued) {
                this._legacyRenderQueued = true;
                queueMicrotask(() => { this._legacyRenderQueued = false; this._renderLegacy(); });
            }
        }
        _stop() { this._reader?.cancel().catch(() => {}); this._reader = null; clearTimeout(this._resultTimer); this._resultTimer = null; clearTimeout(this._summaryTimer); this._summaryTimer = null; this._stopActivityMonitor(); this._closeSSE(); this._sicardStop?.(); }

        _startActivityMonitor() {
            this._stopActivityMonitor();
            this._lastActivity = Date.now();
            this._lastContact = Date.now();
            this._atualizarAcompanhamento();
            this._activityTimer = setInterval(() => this._atualizarAcompanhamento(), 1000);
        }
        _atualizarAcompanhamento() {
            const agora = Date.now(), segundos = Math.max(0, Math.floor((agora - this._startTime) / 1000));
            const minutos = Math.floor(segundos / 60);
            pfsText('elapsed', `${String(minutos).padStart(2,'0')}:${String(segundos % 60).padStart(2,'0')}`);
            const trabalho = Math.floor((agora - this._lastActivity) / 1000);
            pfsText('run-state', this._estadoFinal || (this._cancelPending ? 'Cancelamento solicitado' : trabalho >= 30 ? 'Aguardando atualização' : 'Em execução'));
            pfsText('contact-status', '');
            if (this._workflow) this.renderWorkflow(this._workflow);
            else this._renderLegacy();
        }
        _stopActivityMonitor() { if (this._activityTimer) { clearInterval(this._activityTimer); this._activityTimer = null; } }
        _closeSSE() { if (this._eventSource) { this._eventSource.close(); this._eventSource = null; } }
        _elapsed() { return this._startTime ? ((Date.now() - this._startTime) / 1000).toFixed(1) + 's' : '0.0s'; }
    }

    /* ============================================================
       StatusFeedbackSystem — Overlays de Resultado
       ============================================================ */
    class StatusFeedbackSystem {
        constructor(config = {}) {
            this.config = config;
            this._bound = false;
            this._lastErrorData = null;
            this._onClose = null;
        }

        _bind() {
            if (this._bound) return;
            garantirComponente();
            this.overlay = q('#pfsStatusOverlay');
            if (!this.overlay) { console.error('[PFS] componente de feedback não disponível na página'); return; }
            this.successBox = q('#pfsSuccessBox');
            this.partialBox = q('#pfsPartialBox');
            this.errorBox = q('#pfsErrorBox');
            q('#pfsSuccessOk').addEventListener('click', () => this.fechar());
            q('#pfsSuccessClose')?.addEventListener('click', () => this.fechar());
            q('#pfsPartialClose')?.addEventListener('click', () => this.fechar());
            q('#pfsErrorClose')?.addEventListener('click', () => this.fechar());
            q('#pfsDownloadReport').addEventListener('click', () => this._downloadReport());
            this.overlay.querySelectorAll('.pfs-details-toggle').forEach(toggle => {
                toggle.addEventListener('click', () => {
                    const panel = q('#' + toggle.getAttribute('aria-controls'), toggle.closest('.pfs-box'));
                    panel.hidden = !panel.hidden;
                    toggle.setAttribute('aria-expanded', String(!panel.hidden));
                    toggle.textContent = panel.hidden ? 'Ver detalhes' : 'Ocultar detalhes';
                });
            });
            document.addEventListener('keydown', (e) => {
                if (e.key !== 'Escape' || !this.overlay.classList.contains('pfs-active')) return;
                if (q('#pfsConfirmOverlay.pfs-active') || q('#pfsCredentialOverlay.pfs-active')) return;
                this.fechar();
            });
            this._bound = true;
        }

        _hideAll() { [this.successBox, this.partialBox, this.errorBox].forEach(b => b.classList.remove('pfs-active')); }

        _show(box, data) {
            this._bind(); this._hideAll();
            if (box === this.errorBox) this._clearDownload();
            this._onClose = typeof data?.onClose === 'function' ? data.onClose : null;
            box.querySelectorAll('.pfs-detail-panel').forEach(panel => { panel.hidden = true; });
            box.querySelectorAll('.pfs-details-toggle').forEach(toggle => {
                toggle.setAttribute('aria-expanded', 'false');
                toggle.textContent = 'Ver detalhes';
            });
            box.querySelector('.pfs-body').scrollTop = 0;
            box.classList.add('pfs-active'); this.overlay.classList.add('pfs-active');
            this._aberto = box;
            abrirComFoco(box, box.querySelector('#pfsSuccessOk') || box.querySelector('.pfs-footer .pfs-btn'));
        }

        _setHeader(prefix, box, data, fallbackTitle) {
            const actionTitle = data.actionTitle || data.headerTitle || data.acao || data.action || fallbackTitle || 'Ação Executada';
            const actionSubtitle = data.actionSubtitle || data.headerSubtitle || data.headerSub || '';
            pfsText(`${prefix}-header-title`, actionTitle, box);
            pfsText(`${prefix}-header-sub`, actionSubtitle, box);
        }

        /* ── Sucesso ── */
        mostrarSucesso(data) {
            data = data || {};
            this._bind();
            this._configureDownload(data.arquivoParaDownload, this.successBox);
            this._setHeader('success', this.successBox, data, 'Ação Executada');
            pfsText('success-title', data.title || 'Operação Concluída!', this.successBox);
            pfsParagrafos('success-message', data.message || data.msg || 'Seus dados foram processados com sucesso.', this.successBox);
            this._fillSummary('pfsSuccessSummary', this._buildSummary(data));
            this._renderSubs('pfsSuccessSubprocesses', data.subprocesses || data.sub_processes || []);
            this._show(this.successBox, data);
        }

        _clearDownload() {
            this._downloadVersion = (this._downloadVersion || 0) + 1;
            const actions = q('#pfsDownloadActions', this.overlay);
            if (!actions) return;
            actions.hidden = true;
            actions.querySelectorAll('button').forEach(button => { button.onclick = null; });
        }

        _configureDownload(download, box) {
            this._clearDownload();
            if (!download) return;
            const porLink = typeof download.url === 'string';
            if ((!porLink && !(download.blob instanceof Blob)) || !download.nome) throw new Error('Arquivo de download inválido.');
            if (porLink && new URL(download.url, location.href).origin !== location.origin) throw new Error('Endereço de download inválido.');
            const actions = q('#pfsDownloadActions', this.overlay);
            box.querySelector('.pfs-detail-panel').before(actions);
            const status = q('[data-download="status"]', actions);
            const baixar = q('[data-download="save"]', actions);
            const salvar = q('[data-download="save-as"]', actions);
            const abrir = q('[data-download="open"]', actions);
            const version = this._downloadVersion;
            actions.hidden = false;
            salvar.disabled = baixar.disabled = false;
            status.textContent = !porLink && typeof window.showSaveFilePicker === 'function' ?
                'Escolha como receber o arquivo.' : 'Use Baixar; o navegador decide onde salvar.';
            baixar.onclick = () => {
                try {
                    const url = porLink ? download.url : URL.createObjectURL(download.blob);
                    const link = document.createElement('a');
                    link.href = url;
                    if (!porLink) link.download = download.nome;
                    else if (download.atributoDownload != null) link.setAttribute('download', download.atributoDownload);
                    document.body.appendChild(link); link.click(); link.remove();
                    if (!porLink) setTimeout(() => URL.revokeObjectURL(url), 30000);
                    status.textContent = 'Download iniciado. Acompanhe no navegador.';
                } catch (erro) { status.textContent = 'Não foi possível iniciar o download: ' + erro.message; }
            };
            salvar.hidden = porLink || typeof window.showSaveFilePicker !== 'function';
            salvar.onclick = async () => {
                salvar.disabled = baixar.disabled = true;
                try {
                    const handle = await window.showSaveFilePicker({ suggestedName: download.nome });
                    const stream = await handle.createWritable();
                    try { await stream.write(download.blob); await stream.close(); }
                    catch (erro) {
                        try { await stream.abort(); } catch (falha) { console.warn('Não foi possível cancelar a gravação:', falha); }
                        throw erro;
                    }
                    if (version === this._downloadVersion) status.textContent = 'Arquivo salvo como ' + handle.name + '.';
                } catch (erro) {
                    if (version === this._downloadVersion) status.textContent = erro.name === 'AbortError' ?
                        'Salvamento cancelado. Escolha outra opção.' : 'Não foi possível salvar o arquivo: ' + erro.message;
                } finally { if (version === this._downloadVersion) salvar.disabled = baixar.disabled = false; }
            };
            abrir.hidden = porLink || !/\.pdf$/i.test(download.nome);
            abrir.onclick = () => {
                try {
                    const url = URL.createObjectURL(download.blob);
                    const link = document.createElement('a');
                    link.href = url; link.target = '_blank'; link.rel = 'noopener';
                    document.body.appendChild(link); link.click(); link.remove();
                    setTimeout(() => URL.revokeObjectURL(url), 300000);
                    status.textContent = 'A abertura do PDF foi solicitada ao navegador.';
                } catch (erro) { status.textContent = 'Não foi possível abrir o PDF: ' + erro.message; }
            };
        }

        /* ── Parcial ── */
        mostrarParcial(data) {
            data = data || {};
            this._bind();
            this._configureDownload(data.arquivoParaDownload, this.partialBox);
            this._setHeader('partial', this.partialBox, data, 'Ação Executada');
            pfsText('partial-title', data.title || 'Operação concluída parcialmente', this.partialBox);
            pfsParagrafos('partial-message', data.message || data.msg || 'Existem ressalvas.', this.partialBox);
            this._fillSummary('pfsPartialSummary', this._buildSummary(data));
            this._renderSubs('pfsPartialSubprocesses', data.subprocesses || data.sub_processes || []);
            this._show(this.partialBox, data);
        }

        /* ── Erro ── */
        mostrarErro(data) {
            data = data || {};
            this._bind();
            this._setHeader('error', this.errorBox, typeof data === 'object' ? data : {}, 'Ação Executada');
            const n = this._normalize(data);
            window.SICARDBrowserLogs?.log("erro.processo", {
                status: "erro", origem: "interface", codigo: data.codigo,
                ...(n.status ? { status_http: n.status } : {}),
                ...(n.endpoint ? { rota: n.endpoint } : {})
            }, "error");
            this._lastErrorData = n;

            pfsText('error-title', n.title, this.errorBox);
            const technical = n.technical || [];
            pfsParagrafos('error-message', n.message, this.errorBox);
            pfsText('error-technical', technical.join('\n'), this.errorBox);
            q('[data-pfs="error-technical"]', this.errorBox).hidden = !technical.length;

            const logEl = q('#pfsErrorLog');
            logEl.innerHTML = '';
            if (n.details.length) {
                n.details.forEach(d => { const div = document.createElement('div'); div.style.marginBottom = '4px'; div.textContent = typeof d === 'string' ? d : JSON.stringify(d); logEl.appendChild(div); });
            } else if (n.raw && typeof n.raw !== 'object') {
                logEl.textContent = String(n.raw);
            }
            q('.pfs-error-details', this.errorBox).hidden = !logEl.textContent.trim();

            const solEl = q('#pfsSolution');
            if (n.solution) { solEl.style.display = ''; pfsText('error-solution', n.solution); } else { solEl.style.display = 'none'; }
            const linkEl = q('[data-pfs="error-solution-link"]', this.errorBox);
            linkEl.classList.toggle('pfs-hidden', !n.solutionLink);
            if (n.solutionLink) {
                linkEl.href = n.solutionLink.url;
                linkEl.textContent = n.solutionLink.label;
            } else {
                linkEl.removeAttribute('href');
                linkEl.textContent = '';
            }

            this._show(this.errorBox, data);
        }

        /* ── Fechar ── */
        fechar() {
            if (this.overlay) { this.overlay.classList.remove('pfs-active'); this._hideAll(); }
            this._clearDownload();
            if (this._aberto) { devolverFoco(this._aberto); this._aberto = null; }
            const aoFechar = this._onClose; this._onClose = null;
            if (aoFechar) aoFechar();
            if (this.config.onClose) this.config.onClose();
        }

        /* ── Helpers ── */
        _buildSummary(d) {
            if (Array.isArray(d.summary) && d.summary.length) return d.summary;
            const items = [];
            const id = d.id || d.arquivo_id || d.file_id || d.fileId || null;
            const name = d.nome || d.name || d.arquivo_nome || d.file_name || d.fileName || null;
            const size = d.tamanho || d.size || d.file_size || d.fileSize || null;
            const protocol = d.protocol || null;
            const time = d._elapsed || d.tempo || d.time || null;
            if (id) items.push({ label: 'ID', value: id, icon: 'fa-hashtag' });
            if (name) items.push({ label: 'Arquivo', value: name, icon: 'fa-file' });
            if (size) items.push({ label: 'Tamanho', value: size, icon: 'fa-weight-hanging' });
            if (protocol) items.push({ label: 'Protocolo', value: protocol, icon: 'fa-barcode' });
            if (time) items.push({ label: 'Tempo', value: time, icon: 'fa-clock' });
            return items;
        }

        _fillSummary(containerId, items) {
            const ct = q('#' + containerId);
            if (!ct) return;
            ct.innerHTML = '';
            if (!items.length) { ct.style.display = 'none'; return; }
            ct.style.display = '';
            items.forEach(it => {
                const row = document.createElement('div');
                row.className = 'pfs-file-row';
                row.innerHTML = `<span class="pfs-file-label"><i class="fas ${esc(it.icon || 'fa-info-circle')}" aria-hidden="true"></i> ${esc(it.label)}:</span><span class="pfs-file-value">${esc(String(it.value ?? ''))}</span>`;
                ct.appendChild(row);
            });
        }

        _renderSubs(containerId, subs) {
            const ct = q('#' + containerId); if (!ct) return; ct.innerHTML = '';
            if (!subs || !subs.length) return;
            subs.forEach((sp, i) => {
                const st = (sp.status || sp.state || 'success').toLowerCase();
                const sc = st.includes('warn') ? 'warning' : st.includes('skip') ? 'skip' : (st.includes('err') || st.includes('fail')) ? 'error' : 'success';
                const icons = { success: 'fa-check', warning: 'fa-exclamation', skip: 'fa-forward', error: 'fa-times' };
                const marks = { success: '✓', warning: '⚠', skip: '→', error: '✗' };
                const item = document.createElement('div');
                item.className = `pfs-sp-item pfs-sp--${sc}`;
                item.style.animationDelay = `${i * 0.08}s`;
                let h = `<div class="pfs-sp-icon" aria-hidden="true"><i class="fas ${icons[sc]}"></i></div><span class="pfs-sp-name">${esc(sp.name || sp.subprocess || `Sub ${i + 1}`)}</span><span class="pfs-sp-status" aria-hidden="true">${marks[sc]}</span>`;
                if (sp.detail || sp.message) h += `<span class="pfs-sp-detail">${esc(sp.detail || sp.message)}</span>`;
                if (sp.action_url && sp.action_label) h += `<a href="${esc(sp.action_url)}" class="pfs-sp-action-btn">${esc(sp.action_label)}</a>`;
                item.innerHTML = h;
                /* Ação em código (SICARD): mesmo botão, executado ao clicar e fechando o modal. */
                if (typeof sp.action === 'function' && sp.action_label && !sp.action_url) {
                    const b = document.createElement('button');
                    b.type = 'button'; b.className = 'pfs-sp-action-btn'; b.textContent = sp.action_label;
                    b.addEventListener('click', () => { this.fechar(); sp.action(); });
                    item.appendChild(b);
                }
                ct.appendChild(item);
            });
        }

        _normalize(data) {
            const r = this._normalizeBase(data);
            const ctx = (data && typeof data === 'object') ? data : {};
            const body = (ctx.body && typeof ctx.body === 'object') ? ctx.body : {};
            const tecnico = [];
            r.message = String(r.message || '').replace(/\s*\((HTTP\s+\d{3}\b[^)]*)\)/g, (_m, v) => { tecnico.push(v); return ''; }).trim();
            const t = /HTTP\s+(\d{3})(?:\s+—\s+([A-Z]+)\s+(\S+))?/.exec(tecnico[0] || '');
            r.status = Number(ctx.status || body.status || (t && t[1]) || 0) || null;
            r.method = (ctx.method || (t && t[2]) || '').toUpperCase();
            r.endpoint = ctx.url || ctx.endpoint || body.path || (t && t[3]) || '';
            r.campo = ctx.campo || body.campo || '';
            r.action = ctx.actionTitle || ctx.headerTitle || ctx.acao || '';
            r.elapsed = ctx._elapsed || '';
            r.technical = tecnico.map(v => '(' + v + ')');
            const extras = [];
            if (r.status) extras.push(`Resposta do servidor: HTTP ${r.status} — ${_descreverStatus(r.status)}`);
            if (r.endpoint) extras.push(`Requisição: ${[r.method, r.endpoint].filter(Boolean).join(' ')}`);
            if (r.campo) extras.push(`Campo rejeitado: ${r.campo}`);
            const proprios = r.details.filter(d => String(d).trim() && String(d).replace(/[.\s]+$/, '') !== r.message.replace(/[.\s]+$/, ''));
            r.details = extras.concat(proprios);
            r.solution = ctx.solution || ctx.sugestao || ctx.suggestion || body.solution || body.sugestao || _sugerirSolucao(r);
            const link = ctx.solutionLink;
            if (typeof link?.url === 'string' && typeof link.label === 'string') {
                try {
                    const url = new URL(link.url, window.location.href);
                    if (url.origin === window.location.origin && /^https?:$/.test(url.protocol)) {
                        r.solutionLink = { url: url.href, label: link.label };
                    }
                } catch (_) { /* Um link inválido não impede a exibição da orientação. */ }
            }
            return r;
        }

        _normalizeBase(data) {
            const r = { title: 'Falha no Processo', message: '', details: [], solution: '', raw: data };
            if (typeof data === 'string') { r.message = data; return r; }
            if (data instanceof Error) { r.message = data.message; r.details = data.detail ? [].concat(data.detail).map(String) : []; return r; }
            r.title = data.title || r.title;
            r.message = data.message || data.msg || (typeof data.detail === 'string' ? data.detail : '') || '';
            if (typeof r.message === 'object') r.message = JSON.stringify(r.message);

            const parseList = (arr) => arr.map(e => {
                if (typeof e === 'string') return e;
                if (e && e.msg && e.loc) { const f = Array.isArray(e.loc) ? e.loc.filter(l => l !== 'body').join(' → ') : String(e.loc); return `${f}: ${e.msg}`; }
                return (e && (e.msg || e.message)) || JSON.stringify(e);
            });

            if (Array.isArray(data.errors)) r.details = parseList(data.errors);
            else if (Array.isArray(data.detail)) r.details = parseList(data.detail);
            else if (Array.isArray(data.details)) r.details = parseList(data.details);
            else if (data.details && typeof data.details === 'string') r.details = [data.details];
            else if (data.detail && typeof data.detail === 'string' && data.detail !== r.message) r.details = [data.detail];
            else if (data.detail && typeof data.detail === 'object' && !Array.isArray(data.detail)) {
                r.message = r.message || data.detail.message || data.detail.detail || '';
                if (data.detail.details) r.details = [].concat(data.detail.details).map(String);
            }
            if (!r.message && r.details.length) r.message = r.details[0];
            return r;
        }

        _downloadReport() {
            if (!this._lastErrorData) return;
            const d = this._lastErrorData;
            let bruto;
            try { bruto = JSON.stringify(d.raw instanceof Error ? { message: d.raw.message, status: d.raw.status, body: d.raw.body, stack: d.raw.stack } : d.raw, null, 2); } catch { bruto = String(d.raw); }
            const linha = '═══════════════════════════════════════════';
            const sep = '───────────────────────────────────────────';
            const lines = [
                linha, '  RELATÓRIO DE ERRO — SICARD', linha, '',
                `Data/Hora: ${new Date().toLocaleString('pt-BR')}`,
                `Página:    ${document.title || '—'}`,
                `URL:       ${window.location.href}`, '',
                '1. RESUMO', sep,
                `Título:    ${d.title}`,
                ...(d.action ? [`Ação:      ${d.action}`] : []),
                `Erro:      ${d.message || 'O sistema não recebeu descrição do erro.'}`, '',
                '2. DETALHES', sep,
                ...(d.details.length ? d.details.map(det => `  • ${typeof det === 'string' ? det : JSON.stringify(det)}`) : ['  • Nenhum detalhe adicional foi informado pelo servidor.']),
                ...(d.elapsed ? [`  • Tempo até a falha: ${d.elapsed}`] : []), '',
                '3. SOLUÇÃO SUGERIDA', sep,
                `  ${d.solution}`, '',
                '4. DADOS TÉCNICOS (JSON)', sep, bruto, '',
                `Navegador: ${navigator.userAgent}`
            ];
            const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a'); a.href = url; a.download = SicardNomeArquivo.gerar('SICARD', `erro ${Date.now()}`, 'txt'); a.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }
    }

    /* ============================================================
       ConfirmFeedbackSystem — Modal de Confirmação (Promise<boolean>)
       ============================================================ */
    class ConfirmFeedbackSystem {
        constructor() {
            this._bound = false;
            this._resolve = null;
            this._escHandler = null;
        }

        _bind() {
            if (this._bound) return;
            garantirComponente();
            this.overlay = q('#pfsConfirmOverlay');
            if (!this.overlay) { console.error('[PFS] componente de feedback não disponível na página'); return; }
            this.box = q('#pfsConfirmBox');
            this.closeBtn = q('#pfsConfirmClose');
            this.cancelBtn = q('#pfsConfirmCancel');
            this.okBtn = q('#pfsConfirmOk');

            this.closeBtn.addEventListener('click', () => this._dismiss(false));
            this.cancelBtn.addEventListener('click', () => this._dismiss(false));
            this.okBtn.addEventListener('click', () => this._dismiss(true));
            this.overlay.addEventListener('click', (e) => { if (e.target === this.overlay) this._dismiss(false); });
            this._bound = true;
        }

        /** Abre o modal de confirmação. Retorna Promise<boolean>.
         *  Se opts.input for passado, retorna Promise<string|null> (null = cancelou). */
        confirmar(opts) {
            opts = typeof opts === 'string' ? { message: opts } : (opts || {});
            this._bind();
            if (this._resolve) this._dismiss(false);
            this._inputMode = !!opts.input;
            this._required = !!(opts.input && opts.input.required !== false);

            pfsText('confirm-title', opts.title || 'Confirmar Ação');
            pfsText('confirm-message', opts.message || '');
            pfsText('confirm-warning', opts.warning || '');
            pfsText('confirm-prompt', opts.prompt ?? '');
            pfsText('confirm-cancel-label', opts.cancelLabel || 'Cancelar');
            pfsText('confirm-confirm-label', opts.confirmLabel || 'Continuar');
            pfsText('confirm-input-label', opts.input?.label || '');
            this.okBtn.className = 'pfs-btn ' + (opts.danger ? 'pfs-btn--error' : 'pfs-btn--primary');
            q('#pfsConfirmBox .pfs-header').className = 'pfs-header ' + (opts.danger ? 'pfs-header--error' : 'pfs-header--progress');

            const iconEl = q('#pfsConfirmIcon i');
            if (iconEl) iconEl.className = opts.icon || (opts.danger ? 'fas fa-exclamation-triangle' : 'fas fa-question-circle');

            const inputWrap = q('#pfsConfirmInputWrap');
            this._inputEl = q('#pfsConfirmInput');
            if (inputWrap && this._inputEl) {
                this._inputEl.removeAttribute('aria-invalid');
                if (this._inputMode) {
                    inputWrap.classList.add('pfs-active');
                    this._inputEl.value = opts.input.defaultValue ?? opts.input.value ?? '';
                    this._inputEl.placeholder = opts.input.placeholder || '';
                    this._inputEl.maxLength = opts.input.maxLength || 200;
                } else {
                    inputWrap.classList.remove('pfs-active');
                    this._inputEl.value = '';
                }
            }

            this.box.classList.add('pfs-active');
            this.overlay.classList.add('pfs-active');
            /* Ação perigosa começa com o foco em Cancelar; entrada, no campo. */
            abrirComFoco(this.box, this._inputMode ? this._inputEl : (opts.danger ? this.cancelBtn : this.okBtn));
            if (this._inputMode) setTimeout(() => this._inputEl.select(), 60);

            this._escHandler = (e) => {
                if (e.key === 'Escape') { e.preventDefault(); this._dismiss(false); }
                else if (e.key === 'Enter' && this._inputMode && document.activeElement === this._inputEl) { e.preventDefault(); this._dismiss(true); }
                else if (e.key === 'Tab') {
                    const focaveis = [...this.box.querySelectorAll('button, input')].filter(n => !n.disabled && n.getClientRects().length);
                    const first = focaveis[0], last = focaveis.at(-1);
                    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
                    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
                }
            };
            document.addEventListener('keydown', this._escHandler, true);

            return new Promise(resolve => { this._resolve = resolve; });
        }

        _dismiss(confirmed) {
            if (confirmed && this._inputMode && this._required && !this._inputEl.value.trim()) {
                this._inputEl.setAttribute('aria-invalid', 'true');
                this._inputEl.focus();
                return;
            }
            if (this.overlay) { this.overlay.classList.remove('pfs-active'); this.box.classList.remove('pfs-active'); devolverFoco(this.box); }
            if (this._escHandler) { document.removeEventListener('keydown', this._escHandler, true); this._escHandler = null; }
            if (this._resolve) {
                const r = this._resolve; this._resolve = null;
                if (this._inputMode) { r(confirmed ? (this._inputEl ? this._inputEl.value.trim() : '') : null); }
                else { r(confirmed); }
            }
        }
    }

    /* ============================================================
       CredentialFeedbackSystem — Modal de Credencial (gestor/admin)
       Retorna Promise<{ confirmed: boolean, password: string|null }>
       ============================================================ */
    class CredentialFeedbackSystem {
        constructor() {
            this._bound = false;
            this._resolve = null;
            this._escHandler = null;
            this._currentRole = null;
        }

        _bind() {
            if (this._bound) return;
            garantirComponente();
            this.overlay = q('#pfsCredentialOverlay');
            if (!this.overlay) { console.error('[PFS] componente de feedback não disponível na página'); return; }
            this.box = q('#pfsCredentialBox');
            this.header = q('#pfsCredentialHeader');
            this.headerIcon = q('#pfsCredentialHeaderIcon i');
            this.iconArea = q('#pfsCredentialIconArea');
            this.bodyEl = q('#pfsCredentialAuthorized');
            this.passwordInput = q('#pfsCredentialPassword');
            this.usernameInput = q('#pfsCredentialUsername');
            this.errorInline = q('#pfsCredentialErrorInline');
            this.footer = q('#pfsCredentialFooter');
            this.closeBtn = q('#pfsCredentialClose');
            this.cancelBtn = q('#pfsCredentialCancel');
            this.okBtn = q('#pfsCredentialOk');

            this.closeBtn.addEventListener('click', () => this._dismiss(false));
            this.cancelBtn.addEventListener('click', () => this._dismiss(false));
            this.bodyEl.addEventListener('submit', (event) => {
                event.preventDefault();
                this._onConfirm();
            });
            this.overlay.addEventListener('click', (e) => { if (e.target === this.overlay) this._dismiss(false); });
            this._bound = true;
        }

        /** Abre o modal de credencial para GESTOR. */
        confirmarGestor(opts) { return this._abrir('GESTOR', opts); }

        /** Abre o modal de credencial para ADMIN. */
        confirmarAdmin(opts) { return this._abrir('ADMIN', opts); }

        /** Configuração e abertura genérica. */
        _abrir(role, opts) {
            opts = opts || {};
            this._bind();
            this._currentRole = role;
            const isGestor = role === 'GESTOR';

            this.header.className = 'pfs-header ' + (isGestor ? 'pfs-credential-header--gestor' : 'pfs-credential-header--admin');
            this.headerIcon.className = isGestor ? 'fas fa-user-tie' : 'fas fa-user-shield';

            const roleLabel = isGestor ? 'Gestor' : 'Administrador';
            pfsText('credential-title', opts.title || 'Confirmação de Credencial');

            this.iconArea.className = 'pfs-credential-icon-area ' + (isGestor ? 'pfs-credential-icon-area--gestor' : 'pfs-credential-icon-area--admin');
            const restrictedLabel = q('#pfsCredentialRestrictedLabel');
            if (restrictedLabel) restrictedLabel.className = 'pfs-credential-restricted-label ' + (isGestor ? 'pfs-credential-restricted-label--gestor' : 'pfs-credential-restricted-label--admin');

            const roleLower = roleLabel.toLowerCase();
            const rolePlural = isGestor ? 'gestores' : 'administradores';
            const defaultMsg = 'Esta ação requer credenciais de ' + roleLabel + '!\nDigite sua senha de ' + roleLower + ' ou entre em contato com um dos ' + rolePlural + ' do sistema.';
            pfsText('credential-message', opts.message || defaultMsg);
            pfsText('credential-label', opts.passwordLabel || 'Senha');
            pfsText('credential-cancel-label', opts.cancelLabel || 'Cancelar');
            pfsText('credential-confirm-label', opts.confirmLabel || 'Confirmar');

            this.usernameInput.value = opts.username || window.SLTAdminAuth?.currentUser?.email || '';
            this.passwordInput.value = '';
            this.passwordInput.className = 'pfs-credential-input ' + (isGestor ? 'pfs-credential-input--gestor' : 'pfs-credential-input--admin');
            this.errorInline.textContent = '';
            this.okBtn.className = 'pfs-btn ' + (isGestor ? 'pfs-btn--credential-ok--gestor' : 'pfs-btn--credential-ok--admin');

            this.box.classList.add('pfs-active');
            this.overlay.classList.add('pfs-active');
            abrirComFoco(this.box, this.passwordInput);

            this._escHandler = (e) => { if (e.key === 'Escape') this._dismiss(false); };
            document.addEventListener('keydown', this._escHandler);

            return new Promise(resolve => { this._resolve = resolve; });
        }

        _onConfirm() {
            const pwd = this.passwordInput.value.trim();
            if (!pwd) {
                this.errorInline.textContent = 'Digite sua senha para continuar.';
                this.passwordInput.focus();
                return;
            }
            this.errorInline.textContent = '';
            this._dismiss(true, pwd);
        }

        /** Permite exibir erro externo (ex.: senha incorreta retornada pelo backend). */
        mostrarErro(msg) {
            this._bind();
            if (this.errorInline) this.errorInline.textContent = msg || 'Senha incorreta.';
        }

        _dismiss(confirmed, password) {
            if (this.overlay) { this.overlay.classList.remove('pfs-active'); this.box.classList.remove('pfs-active'); devolverFoco(this.box); }
            if (this._escHandler) { document.removeEventListener('keydown', this._escHandler); this._escHandler = null; }
            if (this._resolve) {
                const r = this._resolve;
                this._resolve = null;
                r({ confirmed: confirmed, password: confirmed ? (password || null) : null });
            }
        }
    }

    /* ============================================================
       Singletons
       ============================================================ */
    let _progressSystem = null;
    const _statusSystem = new StatusFeedbackSystem();
    const _confirmSystem = new ConfirmFeedbackSystem();
    const _credentialSystem = new CredentialFeedbackSystem();

    /* ============================================================
       ProcessFeedback — Wrapper unificado (old + V2 API)
       ============================================================ */
    class ProcessFeedback {
        /* ── Confirm API (Promise<boolean>) ── */
        confirmar(opts) { return _confirmSystem.confirmar(opts); }
        confirm(opts) { return _confirmSystem.confirmar(opts); }

        /* ── Credential API (Promise<{ confirmed, password }>) ── */
        confirmarGestor(opts) { return _credentialSystem.confirmarGestor(opts); }
        confirmarAdmin(opts) { return _credentialSystem.confirmarAdmin(opts); }

        /* ── Old API ── */
        iniciarCadastro(titleOrConfig, tasks, onSuccess, onError) {
            let title = titleOrConfig, cfg = {};
            if (titleOrConfig && typeof titleOrConfig === 'object') {
                cfg = titleOrConfig;
                title = cfg.title || 'Processando';
                tasks = cfg.tasks || [];
                onSuccess = cfg.onSuccess || null;
                onError = cfg.onError || null;
            }
            _progressSystem?._stop();
            _progressSystem = new ProcessFeedbackSystem({ onSuccess, onError, onCancel: cfg.onCancel, onProgressSnapshot: cfg.onProgressSnapshot, cancelButtonLabel: cfg.cancelButtonLabel });
            _progressSystem.iniciar(title, cfg.subtitle || null, tasks || []);
            return _progressSystem;
        }
        tarefa(name, desc) { if (_progressSystem) _progressSystem.tarefaAtual(name, desc); }
        etapa(msg) { if (_progressSystem) _progressSystem.etapa(msg); }
        concluirTarefa(name, msg) { if (_progressSystem) _progressSystem.concluirTarefa(name, msg); }
        sucesso(data) { if (_progressSystem) _progressSystem.sucesso(data); else _statusSystem.mostrarSucesso(data); }
        parcial(data) { this.sucesso({ ...(data || {}), _status: 'partial' }); }
        erro(data) { if (_progressSystem) _progressSystem.erro(data); else _statusSystem.mostrarErro(data); }
        progresso(pct) { if (_progressSystem) _progressSystem.progresso(pct); }
        fechar() { if (_progressSystem) _progressSystem.fechar(); }
        reabrir() { _progressSystem?.reabrir(); }

        /* ── V2 API ── */
        start(title, msg) { const p = this.iniciarCadastro(title || 'Processando', []); if (msg) p.log(msg, 'info'); return p; }
        open(title, msg, o) { const p = this.iniciarCadastro(title || 'Processando', [], o?.onSuccess, o?.onError); if (msg) p.log(msg, 'info'); return p; }
        task(name) { this.tarefa(name); }
        log(msg, type) { if (_progressSystem) _progressSystem.log(msg, type || 'step'); }
        progress(pct) { if (_progressSystem) _progressSystem.progresso(pct); }
        success(title, msg, data) { this.sucesso({ title, message: msg, ...data }); }
        error(data) { this.erro(data); }
        close() { this.fechar(); }

        startSSE(url, opts) {
            _progressSystem?._stop();
            _progressSystem = new ProcessFeedbackSystem(opts || {});
            return _progressSystem.startSSE(url, opts);
        }

        async connectStream(fetchFn, opts) {
            _progressSystem?._stop();
            _progressSystem = new ProcessFeedbackSystem(opts || {});
            return _progressSystem.connectStream(fetchFn, opts);
        }

        /* ── Processar fetch (old API) ── */
        async processar(fetchFn, onSuccess, onError) {
            const owner = _progressSystem;
            try {
                const resp = await fetchFn();
                if (owner !== _progressSystem || owner?._finalizado) { await resp?.body?.cancel(); return; }
                if (!resp) return;
                const ct = resp.headers?.get('content-type') || '';

                if (ct.includes('text/event-stream') || ct.includes('application/x-ndjson')) {
                    if (_progressSystem) { _progressSystem.config.onSuccess = onSuccess; _progressSystem.config.onError = onError; }
                    const reader = resp.body.getReader(), dec = new TextDecoder();
                    if (owner) owner._reader = reader;
                    let buf = '';
                    while (true) {
                        const { done, value } = await reader.read();
                        if (owner !== _progressSystem) { await reader.cancel(); return; }
                        if (owner?._finalizado) { await reader.cancel(); break; }
                        if (done) break;
                        buf += dec.decode(value, { stream: true });
                        const lines = buf.split('\n'); buf = lines.pop();
                        for (const ln of lines) { const t = ln.trim().replace(/^data:\s*/, ''); if (!t) continue; try { if (_progressSystem) _progressSystem._handleEvent(JSON.parse(t)); } catch { if (_progressSystem) _progressSystem.log(t, 'step'); } }
                    }
                    /* A última linha pode chegar sem quebra no fim: também é evento (o SIGMA a descartava). */
                    const resto = buf.trim().replace(/^data:\s*/, '');
                    if (resto) { try { if (_progressSystem) _progressSystem._handleEvent(JSON.parse(resto)); } catch { if (_progressSystem) _progressSystem.log(resto, 'step'); } }
                    return { ok: resp.ok, status: resp.status, stream: true };
                }

                let result;
                const texto = await resp.text();
                if (owner !== _progressSystem || owner?._finalizado) return;
                try { result = texto ? JSON.parse(texto) : {}; } catch { result = { detail: texto }; }
                if (resp.ok) { if (_progressSystem) _progressSystem.sucesso(result); if (onSuccess) onSuccess(result); }
                else { if (_progressSystem) _progressSystem.erro(result); if (onError) onError(result); }
                return { ok: resp.ok, status: resp.status, data: result };
            } catch (err) {
                if (owner !== _progressSystem || owner?._finalizado) return;
                const ed = { detail: err.message || 'Erro de conexão' };
                if (_progressSystem) _progressSystem.erro(ed); if (onError) onError(ed);
                return { ok: false, status: 0, data: ed };
            }
        }

        /* ============================================================
           Integração SICARD — jobs do servidor
           ============================================================ */

        /** Processo corrente (ProcessFeedbackSystem) ou null. */
        get atual() { return _progressSystem; }

        /** Liga (fn) ou desliga (null) o botão CANCELAR do processo corrente. */
        permitirCancelamento(fn, rotulo) {
            const p = _progressSystem; if (!p) return;
            p._bind();
            p.config.onCancel = typeof fn === 'function' ? fn : null;
            p.cancelBtn.hidden = !p.config.onCancel && !p._cancelPending;
            p.cancelBtn.disabled = !!p._cancelPending;
            if (rotulo) { const l = p.cancelBtn.querySelector('.pfs-cancel-label'); if (l) l.textContent = rotulo; }
        }

        /**
         * Traduz o retrato de um job do SICARD para os eventos do SIGMA:
         * etapa_atual → task; log "sucesso" da tarefa em curso → task_complete;
         * demais logs → log; percentual → progress. `eventos_url` abre o canal
         * SSE do job (evento `progresso`) e as atualizações chegam sozinhas.
         * O desfecho (sucesso/erro) continua com quem chamou, que conhece o resultado.
         */
        // Vocabulário fixo: identifica a operação real sem expor nomes/atributos presentes nas mensagens.
        get operacoesObservaveis() { return this._operacoesConsole.map(item => item[1]); }
        get _operacoesConsole() { return [
            [/(?:^|: )Consultando ST_Intersects/i, 'Consultando ST_Intersects no índice espacial'],
            [/(?:^|: )Carregando .+ e preparando índice espacial SQLite/i, 'Carregando geometrias e construindo índice SQLite'],
            [/(?:^|: )Contando vértices/i, 'Contando vértices e dimensionando lotes'],
            [/(?:^|: )Classificando contatos/i, 'Classificando contatos e serializando vínculos'],
            [/(?:^|: )Consolidando campo/i, 'Consolidando valores do campo atual'],
            [/(?:^|: )Calculando medidas descritivas/i, 'Calculando medidas das interseções confirmadas'],
            [/(?:^|: )Verificando validade/i, 'Verificando validade das geometrias'],
            [/(?:^|: )Corrigindo geometrias/i, 'Corrigindo geometrias na cópia de consulta'],
            [/(?:^|: )Preparando dimensões/i, 'Preparando dimensões geométricas'],
            [/(?:^|: )Consolidando trechos/i, 'Consolidando trechos recortados e atributos'],
            [/(?:^|: )Medindo sobreposições/i, 'Medindo sobreposições confirmadas'],
            [/(?:^|: )Associando registros por atributos/i, 'Associando registros por chaves de atributos'],
            [/(?:^|: )Consolidando vínculos/i, 'Consolidando vínculos e campos'],
            [/(?:^|: )Conferindo conservação/i, 'Conferindo conservação geométrica e correspondências'],
            [/(?:^|: )Materializando atributos/i, 'Materializando atributos analíticos e dicionário'],
            [/(?:^|: )Executando OGR/i, 'Executando overlay OGR'],
            [/(?:^|: )Lendo geometrias do overlay/i, 'Conferindo geometrias e predicado do overlay'],
            [/(?:^|: )Carregando geometrias de .+ para o overlay OGR/i, 'Carregando geometrias no overlay OGR'],
            [/(?:^|: )(?:Conferindo, calculando SHA-256|Compactando)/i, 'Conferindo integridade e compactando arquivos'],
            [/(?:^|: )Gravando (?:camada .+ no GeoPackage|apelidos dos campos nas camadas do GeoPackage)/i, 'Gravando camadas e metadados GeoPackage'],
            [/(?:^|: )(?:Preenchendo (?:aba XLSX|dicionário de campos da planilha XLSX)|Gravando arquivo XLSX)/i, 'Preenchendo ou gravando planilha XLSX'],
            [/(?:^|: )(?:Exportando CSV|Gravando dicionário de campos CSV|Gerando (?:arquivos )?JSON e CSV)/i, 'Exportando tabelas CSV'],
            [/(?:^|: )Gravando (?:validação do resultado|configuração e procedência) em JSON/i, 'Gravando metadados e validação JSON'],
            [/(?:^|: )Preparando análise descritiva/i, 'Preparando análise descritiva'],
            [/(?:^|: )Carregando entrada/i, 'Carregando camada de entrada'],
            [/(?:^|: )Lendo a base/i, 'Lendo camada base'],
            [/(?:^|: )Cruzando/i, 'Iniciando cruzamento com a base'],
            [/(?:^|: )(?:Salvando|Persistindo)/i, 'Persistindo resultado'],
        ]; }
        resumoProgresso(job) {
            const out = {};
            for (const key of ['revisao','tarefa_id','percentual','progresso_tarefa','tarefa_concluidas','tarefa_total','fases_concluidas','total_fases'])
                if (typeof job?.[key] === 'number' && Number.isFinite(job[key])) out[key] = job[key];
            for (const key of ['cancelavel','cancelamento_solicitado']) if (typeof job?.[key] === 'boolean') out[key] = job[key];
            for (const key of ['status','tarefa_estado']) if (['pendente','executando','running','concluido','erro','cancelado'].includes(job?.[key])) out[key] = job[key];
            if (['itens','feições','feicoes','geometrias','registros','campos','pares','vértices','vertices','arquivos','bytes'].includes(job?.unidade_tarefa)) out.unidade_tarefa = job.unidade_tarefa;
            if (this.operacoesObservaveis.includes(job?.suboperacao)) out.suboperacao = job.suboperacao;
            else for (const texto of [job?.atividade,job?.detalhe,job?.etapa_atual,job?.etapa]) {
                if (typeof texto !== 'string') continue;
                const atual = texto.slice(0,10000).split(' — ').at(-1);
                const operacao = this._operacoesConsole.find(([pattern])=>pattern.test(atual));
                if (operacao) { out.suboperacao = operacao[1]; break; }
            }
            return Object.freeze(out);
        }
        acompanhar(job) {
            const p = _progressSystem;
            if (!p || !job || p._finalizado) return;
            const st = p._sicard || (p._sicard = { job: null, seq: 0, chave: null, canal: null, url: null, versao: -1, revisao: -1, vivo: false });
            if (String(job.id ?? '') !== st.job) {
                p._retiredJobs ||= new Set();
                if (p._retiredJobs.has(String(job.id ?? ''))) return;
                if (st.job !== null) {
                    p._retiredJobs.add(st.job);
                    p.tasks = []; p.currentTaskIndex = -1; p._history = [];
                    p.logEl.replaceChildren(); p.completedList.replaceChildren(); p.segmentsEl.replaceChildren();
                    p._hierarchyNodes = new Map(); q('#pfsHierarchy').replaceChildren();
                    q('#pfsHierarchy').hidden = true; p.box.classList.remove('pfs-has-hierarchy');
                    pfsText('active-detail', ''); pfsText('last-completed', '');
                    q('#pfsProgressWarning').hidden = true;
                    p.progressoTarefa(null); p._barra(null);
                    p._cancelPending = false; p._workflow = null;
                    p.diagnosticoTecnico(null); q('#pfsDiagnostics').open = false;
                    st.terminal = false; st.detalhe = null;
                }
                st.job = String(job.id ?? ''); st.seq = 0; st.chave = null; st.tarefa = null; st.snapshot = null; st.versao = -1; st.revisao = -1;
                this._fecharCanal(p, st); st.url = null;
                if (job.eventos_url && window.EventSource) {
                    const url = new URL(job.eventos_url, location.href);
                    if (url.origin === location.origin) { st.url = url.href; this._abrirCanal(p, st); }
                }
            }
            p._lastContact = Date.now();
            /* Com o canal entregando, o retrato do polling (que pode estar atrasado) não sobrescreve. */
            if (st.vivo && st.canal && !Number.isFinite(job.revisao)) return;
            this._aplicarJob(p, st, job, 'polling');
        }

        /* Canal SSE do job (evento `progresso`). Sem rede ele é fechado e o polling de
           quem chamou volta a valer; com a rede de volta, reabre sozinho. */
        _abrirCanal(p, st) {
            if (!st.url || st.canal || p._finalizado || !navigator.onLine) return;
            const es = new EventSource(st.url, { withCredentials: true });
            st.canal = es; st.vivo = false;
            es.onerror = () => { if (st.canal === es) st.vivo = false; };
            es.addEventListener('progresso', (ev) => {
                if (st.canal !== es || p._finalizado) return;
                try {
                    const atual = JSON.parse(ev.data), versao = Number(ev.lastEventId);
                    if (String(atual.id ?? '') !== st.job) return;
                    st.vivo = true; p._lastContact = Date.now();
                    if (Number.isFinite(versao)) { if (versao <= st.versao) return; st.versao = versao; }
                    this._aplicarJob(p, st, atual, 'sse');
                    if (['concluido', 'parcial', 'erro', 'cancelado', 'interrompido'].includes(atual.status)) { st.url = null; this._fecharCanal(p, st); }
                } catch { /* retrato inválido: o polling de quem chamou continua valendo */ }
            });
            if (!st.rede) {
                st.rede = () => { if (navigator.onLine) this._abrirCanal(p, st); else this._fecharCanal(p, st); };
                window.addEventListener('offline', st.rede);
                window.addEventListener('online', st.rede);
                p._sicardStop = () => {
                    st.url = null; this._fecharCanal(p, st);
                    window.removeEventListener('offline', st.rede); window.removeEventListener('online', st.rede); st.rede = null;
                };
            }
        }

        _fecharCanal(p, st) { st.canal?.close(); st.canal = null; st.vivo = false; }

        _aplicarLogs(p, st, job) {
            const logs = job.logs || job.etapas || [];
            if (Number.isFinite(job.historico_inicio) && job.historico_inicio > st.seq + 1) {
                p.log(`Histórico incompleto: eventos ${st.seq + 1} a ${job.historico_inicio - 1} não recebidos (retenção do servidor).`, 'warning', logs[0]?.em, false, false);
                st.seq = job.historico_inicio - 1;
            }
            const niveis = { sucesso: 'success', erro: 'error', aviso: 'warning', atencao: 'warning', info: 'info' };
            logs.forEach((e, i) => {
                const seq = Number.isFinite(e?.sequencia) ? e.sequencia : i + 1;
                const msg = e?.mensagem ?? e?.message;
                if (seq <= st.seq || !msg) return;
                if (seq > st.seq + 1) p.log(`Histórico incompleto: eventos ${st.seq + 1} a ${seq - 1} não recebidos (retenção do servidor).`, 'warning', e.em, false, false);
                st.seq = seq;
                const nivel = niveis[e.nivel] || 'info';
                const detalhes = e.detalhes ? Object.entries(e.detalhes).map(([k,v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ') : '';
                p.log(detalhes ? `${msg} — ${detalhes}` : msg, nivel, e.em);
                if (!job.workflow && e.tarefa_id != null && (e.tipo === 'concluido' || (!e.tipo && e.nivel === 'sucesso'))) {
                    const key = `${job.id ?? ''}:${e.tarefa_id}`;
                    let task = p.tasks.find(t => t.id === key);
                    if (!task) {
                        task = { id: key, name: msg, weight: 1, completed: false };
                        p.tasks.push(task);
                        const seg = document.createElement('div'); seg.className = 'pfs-segment'; p.segmentsEl.appendChild(seg);
                        if (p.tasks.length > 250) { p.tasks.shift(); p.segmentsEl.firstElementChild?.remove(); p.currentTaskIndex--; }
                    }
                    if (task) p.concluirTarefa(task.name, 'Concluída', key, e.em, true);
                }
            });
        }

        _aplicarJob(p, st, job, origem = 'polling') {
            if (st.terminal) return;
            const revisao = job.revisao;
            if (Number.isFinite(revisao)) {
                if (revisao <= st.revisao) return;
                st.revisao = revisao;
            }
            if (typeof p.config.onProgressSnapshot === 'function') {
                try { p.config.onProgressSnapshot(this.resumoProgresso(job), origem); } catch { /* Observabilidade não altera o fluxo. */ }
            }
            st.snapshot = job;
            p._progressoExterno = true;
            this._aplicarLogs(p, st, job);
            if (job.cancelamento_solicitado) {
                p._cancelPending = true; p.cancelBtn.disabled = true;
                p.cancelBtn.querySelector('.pfs-cancel-label').textContent = 'CANCELAMENTO SOLICITADO';
            }
            if (job.cancelavel === false && !p._cancelPending) p.cancelBtn.hidden = true;
            if (job.workflow) {
                const structure = JSON.stringify(job.workflow);
                if (structure !== st.structure) { p._touch(); st.structure = structure; }
                p.renderWorkflow(job.workflow);
                p.diagnosticoTecnico(job.diagnostico_tecnico || job.erro);
                p.resumo(job.etapa_atual || job.etapa || job.workflow.nome);
                pfsText('active-detail', job.detalhe || '');
                if (Number.isFinite(job.workflow.percentual)) p.progresso(job.workflow.percentual);
                else p._barra(null);
                if (['concluido','parcial','erro','cancelado','interrompido'].includes(job.status)) {
                    st.terminal = true; st.url = null; this._fecharCanal(p, st);
                    p._estadoFinal = {concluido:'Concluído',parcial:'Resultado parcial',erro:'Interrompido por erro',cancelado:'Cancelado',interrompido:'Interrompido'}[job.status];
                    p._atualizarAcompanhamento(); p._stopActivityMonitor(); p.cancelBtn.hidden = true;
                    p._sicardStop?.();
                    if (job.status === 'cancelado') p.confirmarCancelamento();
                }
                return;
            }
            p.diagnosticoTecnico(job.diagnostico_tecnico || job.erro);
            const etapa = Object.hasOwn(job, 'etapa_atual') ? job.etapa_atual : job.etapa;
            const nome = job.atividade || etapa;
            const chave = job.tarefa_id != null ? `${job.id ?? ''}:${job.tarefa_id}` : nome;
            if (nome && chave !== st.chave) {
                st.chave = chave; st.tarefa = { nome, chave };
                const inicio = (job.logs || job.etapas || []).find(e => e.tarefa_id === job.tarefa_id && e.tipo === 'iniciado');
                p.tarefaAtual(nome, job.detalhe || (job.atividade ? etapa : '') || '', chave, inicio?.em);
            } else if (nome && (job.detalhe || job.atividade)) {
                const detalhe = job.detalhe || etapa || '';
                if (detalhe !== st.detalhe) p.detalhe(detalhe);
            }
            st.detalhe = job.detalhe || (job.atividade ? etapa : '') || '';
            if (st.tarefa && (job.tarefa_estado === 'concluido' || (!job.tarefa_estado && job.progresso_tarefa === 100)))
                p.concluirTarefa(st.tarefa.nome, 'Concluída', st.tarefa.chave);
            if (['erro', 'cancelado'].includes(job.tarefa_estado)) {
                const seg = p.segmentsEl.children[p.currentTaskIndex];
                if (seg) { seg.classList.remove('pfs-segment--active'); seg.classList.add('pfs-segment--error'); }
                p.resumo(`${nome || 'Operação'} — ${job.tarefa_estado === 'erro' ? 'Falhou' : 'Cancelada'}`);
            }
            if (job.status === 'cancelado') p.confirmarCancelamento();
            else if (p._cancelPending) p.resumo('Cancelamento solicitado; aguardando confirmação em um ponto seguro. ' + (job.detalhe || nome || ''));
            p.progressoTarefa(p.tasks[p.currentTaskIndex]?.completed ? null : job.progresso_tarefa,
                job.tarefa_concluidas, job.tarefa_total, job.unidade_tarefa);
            /* Linha de informação: etapa ou fase do job e, quando medido, o percentual da tarefa em curso. */
            const total = Number(job.total ?? job.total_fases), feitas = Number(job.concluidas ?? job.fases_concluidas);
            const rotulo = job.total != null ? 'Etapa' : 'Fase';
            let meta = Number.isFinite(total) && total > 0 && Number.isFinite(feitas) ? `${rotulo} ${Math.min(feitas + (nome ? 1 : 0), total)} de ${total}` : '';
            if (typeof job.progresso_tarefa === 'number' && Number.isFinite(job.progresso_tarefa)) meta = `${meta ? meta + ' · ' : ''}Tarefa atual: ${Math.round(job.progresso_tarefa)}%`;
            if (meta) pfsText('progress-meta', `Avanço das etapas · ${meta}`);
            const pct = job.percentual ?? job.progresso_geral;
            if (typeof pct === 'number' && Number.isFinite(pct)) { p._progressoExterno = true; p.progresso(pct); }
        }
    }

    /* ============================================================
       StatusFeedback — Wrapper direto
       ============================================================ */
    class StatusFeedback {
        sucesso(data) { _statusSystem.mostrarSucesso(data); }
        arquivo(arquivo) {
            _statusSystem.mostrarSucesso({title: 'Arquivo gerado', message: 'Arquivo gerado: ' + arquivo.nome,
                arquivoParaDownload: arquivo});
        }
        link(link) {
            _statusSystem.mostrarSucesso({title: 'Download', message: 'O arquivo será entregue diretamente pelo navegador.',
                arquivoParaDownload: link});
        }
        parcial(data) { _statusSystem.mostrarParcial(data); }
        erro(data) { _statusSystem.mostrarErro(data); }
        fechar() { _statusSystem.fechar(); }
    }

    /* ============================================================
       Globals — compatibilidade total
       ============================================================ */
    const _pfWrapper = new ProcessFeedback();
    const _sfWrapper = new StatusFeedback();

    window.ProcessFeedback = _pfWrapper;
    window.ProcessFeedbackV2 = _pfWrapper;
    window.StatusFeedback = _sfWrapper;
    document.addEventListener('click', event => {
        const link = event.target.closest?.('a[data-sicard-download]');
        if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        _sfWrapper.link({url: link.href, nome: link.textContent.trim() || link.getAttribute('aria-label') || 'Arquivo',
            atributoDownload: link.getAttribute('download')});
    });
    window.ProcessFeedbackSystem = ProcessFeedbackSystem;
    window.StatusFeedbackSystem = StatusFeedbackSystem;
    window.ConfirmFeedbackSystem = ConfirmFeedbackSystem;
    window.CredentialFeedbackSystem = CredentialFeedbackSystem;
    // Toda resposta 403 fica explícita, inclusive quando o chamador ignora o erro.
    // Preserva a resposta original e deixa o tratamento local concluir antes do aviso.
    if (typeof window.fetch === 'function' && !window.fetch.__sicardPermissionFeedback) {
        const originalFetch = window.fetch;
        const guardedFetch = async function (...args) {
            const response = await originalFetch.apply(this, args);
            if (response.status === 403) {
                const body = await response.clone().json().catch(() => ({}));
                const message = typeof body.detail === 'string' ? body.detail : (body.message || 'Ação não autorizada. Seu perfil no SICARD não possui a permissão necessária.');
                setTimeout(() => {
                    const data = {title:'Ação não autorizada', message, status:403,
                        solution:'Solicite a verificação do perfil e das permissões ao responsável pelos acessos.'};
                    if (_progressSystem && !_progressSystem._finalizado) _progressSystem.erro(data);
                    else _statusSystem.mostrarErro(data);
                }, 0);
            }
            return response;
        };
        guardedFetch.__sicardPermissionFeedback = true;
        window.fetch = guardedFetch;
    }
})();
