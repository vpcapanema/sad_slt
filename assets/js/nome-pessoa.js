/* Formata nomes de pessoas ao sair do campo, com a mesma regra da API (api/services/nome_pessoa.py). */
(function (global) {
  "use strict";
  var PARTICULAS = new Set(["da", "das", "de", "do", "dos", "e"]);
  var ROMANOS = /^(?=[ivxlc]+$)c{0,3}(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$/;
  var CAMPOS = '[autocomplete="name"], [data-nome-pessoa], [data-edit-field="nome_completo"]';

  function palavra(texto, inicial) {
    var minuscula = texto.toLocaleLowerCase("pt-BR");
    if (!inicial && PARTICULAS.has(minuscula)) return minuscula;
    if (minuscula.length > 1 && ROMANOS.test(minuscula)) return minuscula.toUpperCase();
    return minuscula.split(/([-'’])/).map(function (parte) {
      return /^[-'’]$/.test(parte) ? parte : parte.charAt(0).toLocaleUpperCase("pt-BR") + parte.slice(1);
    }).join("");
  }

  function formatar(nome) {
    return String(nome == null ? "" : nome).trim().split(/\s+/).filter(Boolean)
      .map(function (p, i) { return palavra(p, i === 0); }).join(" ");
  }

  function aplicar(evento) {
    var campo = evento.target;
    if (!campo || !campo.matches || !campo.matches(CAMPOS) || typeof campo.value !== "string") return;
    var formatado = formatar(campo.value);
    if (formatado !== campo.value) campo.value = formatado;
  }

  // Captura: o valor ja esta formatado quando os demais ouvintes de change e submit o leem.
  document.addEventListener("change", aplicar, true);
  document.addEventListener("focusout", aplicar, true);
  global.SicardNomePessoa = { formatar: formatar };
})(window);
