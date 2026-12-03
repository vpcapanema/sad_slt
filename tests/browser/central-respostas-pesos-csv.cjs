const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require('playwright');

(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    for (const layoutV2 of [false, true]) {
      const html = execFileSync(process.env.SICARD_TEST_PYTHON, ['-c',
        'from api.server import templates; from types import SimpleNamespace; ' +
        "print(templates.env.get_template('paginas/analise_multicriterio/central-respostas.html').render(" +
        "request=SimpleNamespace(url=SimpleNamespace(path='/restrict/analise-multicriterio/central-respostas'),query_params={})," +
        `modo_pagina='julgamentos',layout_v2=${layoutV2 ? 'True' : 'False'}))`
      ], {encoding: 'utf8', env: {...process.env, PYTHONIOENCODING: 'utf-8'}});
      for (const modo of ['todos', 'dimensoes', 'duas_etapas', 'por_grupo']) {
        const page = await browser.newPage({viewport: {width: 1440, height: 900}});
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        const criterios = Array.from({length: 17}, (_, i) => ({nome: i === 0 ? '=Critério; "A"' : 'Item ' + i, dimensao: 'Grupo'}));
        const matriz = criterios.map(() => criterios.map(() => 1));
        const ambiente = {id: 'j1', nome: 'Julgamento CSV', codigo: 'J1', token: 'teste', status: 'ativa',
          modo_comparacao: modo, criterios, n_criterios: criterios.length, convites: [{email: 'teste@example.invalid'}],
          valido_ate: '2027-01-01', total_respostas: 1};
        const resposta = {id: 'r1', nome_completo: 'Teste', email: 'teste@example.invalid', instituicao: 'Teste',
          status: 'enviada', consistente: true, razao_consistencia: 0, matriz_comparacao: matriz};
        const simples = ['todos', 'dimensoes'].includes(modo);
        const analise = {id: 'an1', nome: 'Resultado', codigo: 'AN1', status: 'calculada', consistente: true,
          resposta_ids: ['r1'], respostas_incluidas: 1, pesos_consolidados: criterios.map((_, i) => simples ? (i === 16 ? .2 : .05) : 1 / 17),
          matriz_consolidada: matriz, lambda_max: 17, indice_consistencia: 0, indice_aleatorio: 1.6,
          razao_consistencia: 0, rc_maximo: .1, excluir_inconsistentes: true,
          metodo_agregacao: simples ? 'aij_media_aritmetica' : modo === 'por_grupo' ? 'pesos_por_dimensao' : 'media_pesos_individuais',
          criado_por_nome: 'Ana Gestora', criado_por_tipo: 'Gestor',
          estatisticas_analise: {criterios_atribuidos: criterios}};
        if (!simples) {
          analise.estatisticas_analise.pesos_locais = criterios.map(() => 1 / 17);
          analise.estatisticas_analise.medida_tendencia_central = 'aritmetica';
          analise.pesos_criterios = criterios.map((c, i) => ({criterio_indice: i, criterio: c.nome,
            codigo: 'CT' + (i + 1), dimensao: 'Grupo', ranking: i + 1, peso_global: 1 / 17}));
        }
        if (modo === 'dimensoes' && layoutV2) {
          analise.pesos_criterios = criterios.map((c, i) => ({criterio_indice: i, criterio: c.nome,
            codigo: 'CT' + (i + 1), dimensao: c.dimensao, peso_global: analise.pesos_consolidados[i]}))
            .sort((a, b) => b.peso_global - a.peso_global).map((linha, i) => ({...linha, ranking: i + 1}));
        }
        const workspace = {ambiente, respostas: [resposta], analises: [analise,
          {...analise, id: 'an2', nome: 'Outra análise homologada', codigo: 'AN2', status: 'homologada'}], recortes: [],
          participacao: {convidados: 1, nao_iniciados: 0, em_preenchimento: 0, enviadas: 1, consistentes: 1, inconsistentes: 0},
          estatisticas: {por_par: []}};
        const csvRequests = [];
        await page.route('**/*', route => {
          const url = new URL(route.request().url()), pathname = url.pathname;
          if (pathname.endsWith('/analises/an1/relatorio.csv')) {
            csvRequests.push(pathname);
            return route.fulfill({body: '\ufeffcsv do servidor', headers: {'content-type': 'text/csv; charset=utf-8',
              'content-disposition': 'attachment; filename="Julgamento_CSV_dados_analise_ahp.csv"'}});
          }
          if (pathname.startsWith('/api/')) {
            let json = [];
            if (pathname.endsWith('/auth/me')) json = {id: 'u', tipo_usuario: 'ANALISTA', permissoes: {'mad.visualizar': true, 'mad.operar': true}};
            if (pathname.endsWith('/auth/session')) json = {authenticated: true};
            if (pathname.endsWith('/ambientes')) json = [ambiente];
            if (pathname.endsWith('/espaco-analitico')) json = workspace;
            return route.fulfill({json});
          }
          if (pathname === '/restrict/analise-multicriterio/central-respostas') return route.fulfill({contentType: 'text/html', body: html});
          const file = path.join(process.cwd(), pathname.replace(/^\//, ''));
          if (url.hostname === 'sicard.local' && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({path: file});
          return route.fulfill({status: 404, body: ''});
        });
        await page.goto('http://sicard.local/restrict/analise-multicriterio/central-respostas');
        await page.locator('[data-analysis-round="j1"]').check();
        await page.locator('#ami-judgments-view-action').click();
        const lista = page.locator('#ami-global-results .ami-global-analises');
        await lista.locator('tbody tr').first().waitFor();
        assert.equal(await lista.locator('tbody tr').count(), 2);
        assert.deepEqual((await lista.locator('thead th').allInnerTexts()).slice(1, 4).map(t => t.trim()), ['Nome da análise', 'Código', 'Situação']);
        assert.equal(await lista.locator('.cg-botao').count(), 2, 'Botões dos grupos de colunas');
        assert.equal(await lista.locator('tr[data-analise-global="an1"] td', {hasText: 'Ana Gestora (Gestor)'}).count(), 1, 'Coluna Criado por');
        assert.match(await page.locator('#ami-analysis-workspace').innerText(), /Consolidação das respostas/, 'Acentuação do template');
        assert.equal(await page.locator('#ami-global-result-detail').innerHTML(), '', 'Nada é carregado antes de Visualizar');
        const verAnalise = lista.getByRole('button', {name: 'Visualizar a análise selecionada'});
        assert.equal(await verAnalise.isDisabled(), true);
        const homologada = lista.locator('tr[data-analise-global="an2"] td[data-ami-status]').first();
        assert.equal(await homologada.innerText(), 'Homologada');
        assert.equal(await homologada.evaluate(el => getComputedStyle(el).color), 'rgb(22, 101, 52)');
        await lista.locator('.cg-botao', {hasText: 'C'}).click();
        assert.equal(await lista.locator('th', {hasText: 'Consistência'}).isVisible(), false);
        await lista.locator('.cg-botao', {hasText: 'C'}).click();
        await lista.locator('tr[data-analise-global="an1"] input[type="checkbox"]').check();
        await verAnalise.click();
        const results = page.locator('#ami-global-result-detail');
        await results.locator('table tbody tr').first().waitFor();
        assert.equal(await page.locator('#ami-global-results .ami-global-result-hint').isVisible(), false);
        assert.equal(await page.locator('#ami-analysis-local-consolidation').isVisible(), modo !== 'duas_etapas');
        assert.equal(await page.locator('#ami-global-results-section').isVisible(), true);
        assert.equal(await page.locator('#ami-analysis-local-results').isVisible(), modo === 'por_grupo');
        assert.match(await results.innerText(), modo === 'dimensoes' ? /pesos globais das dimensões/ : /pesos globais dos critérios/);
        const servidor = modo !== 'por_grupo';
        const report = results.locator('[data-relatorio-pesos]');
        assert.equal(await report.isVisible(), servidor);
        if (servidor) assert.equal(await report.evaluate(el => el.nextElementSibling.hasAttribute('data-csv-pesos')), true);
        const controls = results.locator('table');
        assert.equal(await controls.locator('tbody tr').count(), 15);
        if (simples) {
          assert.match(await controls.locator('tbody tr').first().innerText(), new RegExp((modo === 'dimensoes' ? 'DM' : 'CT') + '17'));
          assert.match(await controls.locator('tbody tr').first().innerText(), /20%/);
        }
        const style = await controls.locator('thead th').last().evaluate(el => {
          const css = getComputedStyle(el); return {font: css.fontFamily, size: css.fontSize, bg: css.backgroundColor};
        });
        assert.match(style.font, /Montserrat/);
        assert.equal(style.size, '11.52px');
        assert.equal(style.bg, 'rgb(0, 59, 90)');
        const column = results.getByRole('combobox', {name: 'Coluna do filtro'});
        await column.selectOption({label: 'Código'});
        await results.getByRole('combobox', {name: 'Valor do filtro'}).selectOption((modo === 'dimensoes' ? 'DM' : 'CT') + '1');
        await controls.locator('tbody input[type="checkbox"]').check();
        const selectedDownload = page.waitForEvent('download');
        await results.getByRole('button', {name: 'Exportar selecionados', exact: true}).click();
        assert.equal(fs.readFileSync(await (await selectedDownload).path(), 'utf8').split('\r\n').length, 2);
        const download = page.waitForEvent('download');
        await results.locator('[data-csv-pesos]').click();
        const csvDownload = await download;
        const csv = fs.readFileSync(await csvDownload.path(), 'utf8');
        if (servidor) {
          assert.deepEqual(csvRequests, ['/api/ahp/comparacao-colaborativa/analises/an1/relatorio.csv']);
          assert.equal(csvDownload.suggestedFilename(), 'Julgamento_CSV_dados_analise_ahp.csv');
          assert.match(csv, /csv do servidor/);
          await page.locator('#pfsStatusOverlay .pfs-box.pfs-active .pfs-close').click();
        } else {
          assert.deepEqual(csvRequests, []);
          assert.match(csvDownload.suggestedFilename(), /^Julgamento_CSV_.*\.csv$/);
          assert.equal(csv.charCodeAt(0), 0xFEFF);
          assert.equal(csv.split('\r\n').length, 18, 'Cabeçalho e todas as 17 linhas, mesmo sob filtro e paginação');
          assert.match(csv, /"'=Critério; ""A"""/);
          assert.doesNotMatch(csv.split('\r\n')[0], /Selecionar/);
          assert.match(csv, /5,8824%/);
        }
        for (const width of [1440, 390]) {
          await page.setViewportSize({width, height: 900});
          const geometry = await results.locator('[data-csv-pesos]').evaluate(button => {
            const pdf = (button.parentElement.querySelector('[data-relatorio-pesos]') || button).getBoundingClientRect(), csv = button.getBoundingClientRect();
            return {difference: Math.abs(pdf.height - csv.height), right: csv.right, width: innerWidth};
          });
          assert.ok(geometry.difference <= 2);
          assert.ok(geometry.right <= geometry.width + 2);
          if (modo === 'dimensoes' && process.env.SICARD_TEST_SCREENSHOT_DIR) {
            await page.locator('#ami-global-results-section').screenshot({path: path.join(process.env.SICARD_TEST_SCREENSHOT_DIR, `pesos-${layoutV2 ? 'v2' : 'v1'}-${width}.png`)});
          }
        }
        assert.deepEqual(errors, [], modo);
        await page.close();
      }
    }
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
