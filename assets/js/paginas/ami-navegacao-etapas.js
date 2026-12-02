(function () {
  "use strict";
  var fluxo = document.querySelector(".ami2-flow");
  var lista = document.getElementById("ami2-etapas-lista");
  if (!fluxo || !lista) return;
  var pendente = 0;
  var proximoId = 1;

  function visiveis() {
    return Array.prototype.filter.call(fluxo.children, function (el) {
      return el.classList.contains("ahp-subcard") && !el.hidden && !el.classList.contains("is-hidden");
    });
  }

  var assinatura = null;

  function assinar(secoes) {
    return secoes.map(function (secao) {
      var titulo = secao.querySelector(":scope > .ahp-subsection-title");
      return (secao.id || "") + "|" + (titulo ? titulo.textContent.replace(/\s+/g, " ").trim() : "");
    }).join("\n");
  }

  function reconstruir() {
    pendente = 0;
    var secoes = visiveis();
    var nova = assinar(secoes);
    if (nova === assinatura) { marcarAtiva(); return; }
    assinatura = nova;
    lista.innerHTML = "";
    secoes.forEach(function (secao) {
      var titulo = secao.querySelector(":scope > .ahp-subsection-title");
      if (!titulo) return;
      if (!secao.id) secao.id = "ami2-etapa-" + proximoId++;
      var numero = titulo.querySelector(".ahp-subsection-num");
      var textos = titulo.querySelectorAll("span:not(.ahp-subsection-num)");
      var item = document.createElement("li");
      var link = document.createElement("a");
      link.href = "#" + secao.id;
      link.dataset.alvo = secao.id;
      var badge = document.createElement("span");
      badge.className = "ami2-etapas__num";
      badge.textContent = numero ? numero.textContent : "";
      var nome = document.createElement("span");
      nome.className = "ami2-etapas__nome";
      nome.textContent = textos.length ? textos[textos.length - 1].textContent.trim() : "";
      link.append(badge, nome);
      item.appendChild(link);
      lista.appendChild(item);
    });
    marcarAtiva();
  }

  function agendar() {
    if (!pendente) pendente = requestAnimationFrame(reconstruir);
  }

  function marcarAtiva() {
    var links = lista.querySelectorAll("a");
    var ativa = null;
    var limite = window.innerHeight * 0.35;
    links.forEach(function (link) {
      var alvo = document.getElementById(link.dataset.alvo);
      if (alvo && alvo.getBoundingClientRect().top <= limite) ativa = link;
    });
    if (!ativa && links.length) ativa = links[0];
    links.forEach(function (link) {
      if (link === ativa) link.setAttribute("aria-current", "step");
      else link.removeAttribute("aria-current");
    });
  }

  lista.addEventListener("click", function (evento) {
    var link = evento.target.closest("a");
    if (!link) return;
    evento.preventDefault();
    var alvo = document.getElementById(link.dataset.alvo);
    if (alvo) alvo.scrollIntoView({ behavior: "smooth", block: "start" });
  });
  new MutationObserver(function (registros) {
    var relevante = registros.some(function (r) {
      var alvo = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      if (!alvo) return false;
      if (r.type === "attributes") return alvo.classList.contains("ahp-subcard");
      return Boolean(alvo.closest(".ahp-subsection-title")) || alvo === fluxo;
    });
    if (relevante) agendar();
  }).observe(fluxo, {
    subtree: true, childList: true, characterData: true,
    attributes: true, attributeFilter: ["class", "hidden"]
  });
  window.addEventListener("scroll", function () { requestAnimationFrame(marcarAtiva); }, { passive: true });
  reconstruir();
})();
