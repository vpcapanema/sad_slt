/* Formata nomes de registros ao sair do campo, com a mesma regra da API (api/services/nome_registro.py). */
(function (global) {
  "use strict";
  var SIGLAS = new Set(["ahp", "csv", "der", "dnit", "gis", "ibge", "mad", "pdf", "pli", "rc", "sicard", "sigma", "slt", "sp", "ui"]);
  var PARES = {")": "(", "]": "[", "}": "{"};
  var FINAL = /^[\s\-–—_:;,.!?]+|[\s\-–—_:;,.!?]+$/g;

  function semDelimitadoresOrfaos(texto) {
    var abertos = [], remover = new Set(), chars = Array.from(texto);
    chars.forEach(function (c, i) {
      if ("([{".indexOf(c) >= 0) abertos.push(i);
      else if (PARES[c]) {
        if (abertos.length && chars[abertos[abertos.length - 1]] === PARES[c]) abertos.pop();
        else remover.add(i);
      }
    });
    abertos.forEach(function (i) { remover.add(i); });
    return chars.filter(function (c, i) { return !remover.has(i); }).join("");
  }

  function formatar(nome) {
    var texto = semDelimitadoresOrfaos(String(nome == null ? "" : nome)).split(/\s+/).filter(Boolean).join(" ").replace(FINAL, "");
    var caixaAlta = /\p{L}/u.test(texto) && !/\p{Ll}/u.test(texto);
    texto = texto.split(" ").map(function (palavra) {
      var comAlgarismo = /\d/.test(palavra);
      return palavra.split(/([^\p{L}\p{N}_]+)/u).map(function (parte) {
        var minuscula = parte.toLocaleLowerCase("pt-BR");
        if (SIGLAS.has(minuscula)) return parte.toLocaleUpperCase("pt-BR");
        return caixaAlta && !comAlgarismo ? minuscula : parte;
      }).join("");
    }).join(" ");
    return texto.replace(/\p{L}/u, function (c) { return c.toLocaleUpperCase("pt-BR"); });
  }

  function aplicar(evento) {
    var campo = evento.target;
    if (!campo || !campo.matches || !campo.matches("[data-nome-registro]") || typeof campo.value !== "string") return;
    var formatado = formatar(campo.value);
    if (formatado !== campo.value) campo.value = formatado;
  }

  // Captura: o valor ja esta formatado quando os demais ouvintes de change e submit o leem.
  document.addEventListener("change", aplicar, true);
  document.addEventListener("focusout", aplicar, true);
  global.SicardNomeRegistro = { formatar: formatar };
})(window);
