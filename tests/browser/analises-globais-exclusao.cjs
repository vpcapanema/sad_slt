const {chromium} = require('playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    await page.setContent('<body class="ami-page ami-espaco-page"><main class="ami-main"><div><div class="matriz-table-wrap"><table><thead><tr><th>Nome</th></tr></thead><tbody>' +
      ['a', 'b', 'c'].map(id => '<tr data-analise-global="' + id + '"><td>Análise ' + id + '</td></tr>').join('') +
      '</tbody></table></div></div></main></body>');
    await page.addStyleTag({path: 'assets/css/app.css'});
    await page.addStyleTag({path: 'assets/css/admin-table-controls.css'});
    await page.addStyleTag({path: 'assets/css/table-standard.css'});
    await page.addStyleTag({path: 'assets/css/paginas/ami-report-tables.css'});
    await page.addStyleTag({path: 'assets/css/paginas/ami-espaco-secoes.css'});
    await page.addScriptTag({path: 'assets/js/table-standard.js'});
    await page.addScriptTag({path: 'assets/js/analysis-table-controls.js'});
    const source = fs.readFileSync('assets/js/paginas/analise-multicriterio-julgamentos.js', 'utf8');
    const functions = source.slice(source.indexOf('  function adicionarControlesPesosGlobais('),
      source.indexOf('  var analiseGlobalExibida'));
    await page.addScriptTag({content: `
      var analysisMode = 'edit', analysisSaving = false, analysisScope = null;
      var analysisWorkspace = {ambiente: {id: 'ambiente'}}, calls = [], confirmed = false;
      var ProcessFeedback = {confirmar: async () => confirmed};
      function syncAnalysisMode() { document.querySelector('table').analysisControls.draw(); }
      async function api(url, options) { calls.push({url, options}); return {}; }
      async function executarOperacao(title, action, refresh) { await action(); await refresh(); }
      function renderAnalysisWorkspace() {}
      ${functions}
      var table = document.querySelector('table');
      SLTAnalysisTable(table);
      adicionarControlesPesosGlobais(table, [
        {id:'a', nome:'A', codigo:'AN-A', status:'calculada'},
        {id:'b', nome:'B', codigo:'AN-B', status:'calculada'},
        {id:'c', nome:'C', codigo:'AN-C', status:'homologada'}
      ]);
      var view = document.createElement('button');
      view.textContent = 'Visualizar';
      document.querySelector('.admin-actions').prepend(view);
    `});
    const remove = page.getByRole('button', {name: 'Excluir selecionados', exact: true});
    const clear = page.getByRole('button', {name: 'Limpar seleção', exact: true});
    const select = id => page.locator('[data-analise-global="' + id + '"] input');
    assert.equal(await remove.isDisabled(), true);
    assert.equal(await clear.locator('.fa-broom').count(), 1);
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({width, height: 900});
      const style = await remove.evaluate(button => {
        const css = getComputedStyle(button);
        return {width: parseFloat(css.width), height: parseFloat(css.height), radius: css.borderRadius};
      });
      assert.ok(Math.abs(style.width - 33.84) < 1);
      assert.ok(Math.abs(style.height - 33.84) < 1);
      assert.equal(style.radius, '6px');
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
    }
    await select('a').check();
    await clear.click();
    assert.equal(await select('a').isChecked(), false);
    assert.deepEqual(await page.evaluate(() => calls), []);
    await select('a').check();
    await select('b').check();
    await remove.click();
    assert.deepEqual(await page.evaluate(() => calls), [], 'Cancelar não envia DELETE');
    await select('c').check();
    assert.equal(await remove.isDisabled(), true, 'Homologada bloqueia o lote inteiro');
    await select('c').uncheck();
    await page.evaluate(() => { confirmed = true; });
    await remove.click();
    await page.waitForFunction(() => calls.length === 2);
    const calls = await page.evaluate(() => window.calls);
    assert.equal(calls[0].url, '/api/ahp/comparacao-colaborativa/ambientes/ambiente/analises');
    assert.equal(calls[0].options.method, 'DELETE');
    assert.deepEqual(JSON.parse(calls[0].options.body), {ids: ['a', 'b']});
    assert.match(calls[1].url, /\/espaco-analitico$/);
    await page.evaluate(() => { analysisMode = 'view'; syncAnalysisMode(); });
    assert.equal(await remove.isDisabled(), true);
    console.log('OK: vassoura, seleção, confirmação, lote por IDs, homologação e modo leitura.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
