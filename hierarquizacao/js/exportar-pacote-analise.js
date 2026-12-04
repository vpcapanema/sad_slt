import {base} from '../../geoespacial/extracao-atributos/api.js';

export async function exportarPacoteAnalise(rota, dados, informar) {
  const gerar = 'Preparar o pacote';
  const baixar = 'Receber o pacote';
  const processo = window.ProcessFeedback.iniciarCadastro({
    title: 'Baixar os arquivos da análise', tasks: [gerar, baixar],
  });
  const url = `${base}${rota}/pacote`;
  const preparacao = 'Gerando o relatório, as tabelas e as camadas da análise no Storage…';
  informar(preparacao);
  processo.tarefaAtual(gerar, preparacao);
  try {
    const resposta = await fetch(url, {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(dados),
    });
    if (!resposta.ok) {
      if (window.SicardApiErro) throw await window.SicardApiErro.deResposta(resposta, {method: 'POST', url});
      const corpo = await resposta.json().catch(() => null);
      const erro = new Error(typeof corpo?.detail === 'string' ? corpo.detail :
        `O servidor não conseguiu gerar o pacote (HTTP ${resposta.status}).`);
      erro.status = resposta.status;
      throw erro;
    }
    if (!resposta.headers.get('content-type')?.includes('application/zip')) {
      throw new Error('O servidor não retornou um pacote ZIP.');
    }
    processo.concluirTarefa(gerar);
    processo.tarefaAtual(baixar, 'Recebendo o arquivo ZIP para entregar ao navegador.');
    const arquivo = await resposta.blob();
    if (!arquivo.size) throw new Error('O servidor retornou um pacote ZIP vazio.');
    const nome = SicardNomeArquivo.daResposta(resposta,
      SicardNomeArquivo.gerar('Analise Territorial', 'relatorio e camadas', 'zip'));
    processo.concluirTarefa(baixar);
    const mensagem = 'Pacote gravado no Storage. O relatório, as tabelas e as camadas estão prontos para baixar.';
    informar(mensagem);
    processo.sucesso({title: 'Pacote gerado', message: mensagem, arquivoParaDownload: {blob: arquivo, nome}});
  } catch (erro) {
    const mensagem = erro instanceof TypeError ? 'A conexão com o servidor foi interrompida durante a exportação.' :
      erro.message;
    informar(mensagem);
    processo.erro({title: 'Não foi possível baixar os arquivos da análise', message: mensagem, status: erro.status});
  }
}
