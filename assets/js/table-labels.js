(function () {
  "use strict";

  var LABEL_SELECTOR = ".sicard-table-label, .ami-table-label";
  var FILTER_SELECTOR = ".admin-filter-bar";
  var WRAPPER_SELECTOR = [
    ".ami-filtered-table", ".ami-table-wrap", ".ami-pairwise-scroll", ".matriz-table-wrap",
    ".hier-table-shell", ".collab-table-wrap", ".admin-table-shell", ".admin-table-wrap", ".ea-table-wrap",
    ".fase-table-wrap", ".table-scroll", ".table-wrap", ".geo-explorer-table-wrap",
    ".mlb-table", ".gp-operation-result-table", ".gerador-tabela-scroll"
  ].join(",");
  var HEADING_SELECTOR = "h1, h2, h3, h4, h5, h6, [role=heading], .ahp-section-label, .ahp-subsection-title, summary";

  function cleanText(value) {
    return String(value || "").replace(/\s+/g, " ").replace(/^\d+(?:\.\d+)*\s*/, "").replace(/^[\s.:;—–-]+/u, "").trim();
  }

  function sentenceCase(value) {
    return value.replace(/^([A-ZÀ-Þ])(?=[a-zà-ÿ])/u, function (_match, first) { return first.toLocaleLowerCase("pt-BR"); });
  }

  function headingText(element) {
    if (!element) return "";
    var copy = element.cloneNode(true);
    copy.querySelectorAll("i, svg, .ahp-subsection-num, .ahp-section-index-icon, [aria-hidden=true]").forEach(function (item) { item.remove(); });
    return cleanText(copy.textContent);
  }

  function directHeading(element, table) {
    return Array.prototype.slice.call(element.children).filter(function (child) {
      return child.matches(HEADING_SELECTOR) && (child.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING);
    }).pop() || null;
  }

  function nearbyHeading(table) {
    var current = table.parentElement;
    while (current && current !== document.body) {
      var heading = directHeading(current, table);
      if (heading) return headingText(heading);

      var sibling = current.previousElementSibling;
      while (sibling) {
        if (sibling.matches(HEADING_SELECTOR)) return headingText(sibling);
        heading = directHeading(sibling, current);
        if (heading) return headingText(heading);
        sibling = sibling.previousElementSibling;
      }
      current = current.parentElement;
    }
    return "";
  }

  function tableContext(table) {
    var caption = table.caption && cleanText(table.caption.textContent);
    var demandType = { plano: "planos", programa: "programas", projeto: "projetos" }[table.dataset.demandasTable];
    if (demandType) return demandType;
    return cleanText(table.dataset.tableTitle) || caption || cleanText(table.getAttribute("aria-label")) || nearbyHeading(table) ||
      Array.prototype.slice.call(table.querySelectorAll("thead th")).map(function (cell) { return cleanText(cell.textContent); }).filter(Boolean).slice(0, 3).join(", ") || "registros exibidos";
  }

  function articleFor(context) {
    var text = cleanText(context), leadingArticle = text.match(/^(os|as|o|a)\s+/i);
    if (leadingArticle) {
      var article = leadingArticle[1].toLowerCase();
      return article === "os" ? "dos" : article === "as" ? "das" : article === "o" ? "do" : "da";
    }
    var first = (text.match(/[\p{L}\p{N}]+/u) || [""])[0].toLocaleLowerCase("pt-BR");
    var masculineA = /^(programa|sistema|tema|mapa|esquema|problema|diagrama|idioma|clima|poema|dia|artefato)$/i;
    var femininePlural = /^(áreas|demandas|camadas|respostas|pendências|configurações|operações|informações|ações|opções|hierarquizações|instituições|dimensões|regras|análises|matrizes|prioridades|categorias|atividades)$/i;
    var masculinePlural = /^(julgamentos|julgadores|índices|pesos|resultados|processos|dados|registros|colaboradores|critérios|indicadores|grupos|projetos|objetos|envios|convites|documentos|parâmetros|atributos|elementos|especialistas|municípios)$/i;
    if (masculineA.test(first)) return "do";
    if (femininePlural.test(first) || /(?:ções|dades|agens)$/.test(first)) return "das";
    if (masculinePlural.test(first) || /(?:mentos|adores|ores)$/.test(first)) return "dos";
    if (/(?:ção|dade|agem|ência|ura|ização|oria|ia)$/.test(first) || /a$/.test(first)) return "da";
    if (/(?:mento|ário|ismo)$/.test(first) || /o$/.test(first)) return "do";
    return "de";
  }

  function isMatrix(table, context) {
    return /matriz|matrix|paread[ao]|pairwise/i.test([
      table.className, table.getAttribute("data-role"), table.getAttribute("aria-label"), context
    ].join(" ")) || /\bcomparison\b/i.test(table.className);
  }

  function labelText(table) {
    var context = sentenceCase(tableContext(table).replace(/^(?:Tabela|Matriz)\s+/i, ""));
    if (isMatrix(table, context)) {
      if (/^(?:de|da|das|do|dos)\s+/i.test(context)) return "Matriz " + context;
      return "Matriz " + articleFor(context) + " " + context;
    }
    if (/^(?:de|da|das|do|dos)\s+/i.test(context)) return "Tabela " + context;
    return "Tabela " + articleFor(context) + " " + context;
  }

  function tableContainer(table) {
    var shell = table.closest(".admin-table-shell");
    if (shell) return shell;
    var filters = table.closest(".ami-filtered-table");
    if (filters && filters.querySelectorAll("table").length === 1) return filters;
    return table.closest(WRAPPER_SELECTOR) || table;
  }

  function blockAnchor(container) {
    var anchor = container, previous = anchor.previousElementSibling;
    while (previous && previous.matches(FILTER_SELECTOR)) {
      anchor = previous;
      previous = anchor.previousElementSibling;
    }
    while (anchor.parentElement && anchor.parentElement.tagName === "DETAILS") anchor = anchor.parentElement;
    return anchor;
  }

  function existingLabel(anchor) {
    var previous = anchor.previousElementSibling;
    return previous && previous.matches(LABEL_SELECTOR) ? previous : null;
  }

  function removeDuplicateLabels(label) {
    var previous = label.previousElementSibling;
    while (previous && previous.matches(LABEL_SELECTOR) && previous.textContent === label.textContent) {
      previous.remove();
      previous = label.previousElementSibling;
    }
  }

  function tableOf(node) {
    while (node && node.matches && node.matches(FILTER_SELECTOR)) node = node.nextElementSibling;
    if (!node) return null;
    return node.matches("table") ? node : node.querySelector("table");
  }

  function containingSection(table, label) {
    return label.closest("dialog, [role=dialog], section, article, .card, .ahp-subcard, details") || table.closest("main") || document.body;
  }

  // Elementos irmãos com mesma tag, classe, estilo inline e fonte herdada compartilham o tamanho de fonte;
  // medir um por assinatura evita centenas de milhares de leituras de estilo calculado em tabelas grandes.
  function maxFont(root, excludeLabels) {
    var fonts = new Map(), seen = new Map(), maximum = 0;
    [root].concat(Array.prototype.slice.call(root.querySelectorAll("*"))).forEach(function (element) {
      if (excludeLabels && element.matches(LABEL_SELECTOR)) return;
      var inherited = element === root ? "" : fonts.get(element.parentElement);
      var key = element === root ? null : inherited + "|" + element.tagName + "|" + element.getAttribute("class") + "|" + element.getAttribute("style");
      var size = key !== null && seen.has(key) ? seen.get(key) : parseFloat(getComputedStyle(element).fontSize) || 0;
      if (key !== null) seen.set(key, size);
      fonts.set(element, size);
      if (size > maximum) maximum = size;
    });
    return maximum;
  }

  // Dentro de uma varredura/lote, a maior fonte de cada seção é medida uma só vez (a seção pode ter milhares de nós).
  var sectionFontCache = null;
  function withSectionFontCache(work) {
    if (sectionFontCache) return work();
    sectionFontCache = new Map();
    try { return work(); } finally { sectionFontCache = null; }
  }

  function sectionFont(section) {
    if (!sectionFontCache) return maxFont(section, true);
    if (!sectionFontCache.has(section)) sectionFontCache.set(section, maxFont(section, true));
    return sectionFontCache.get(section);
  }

  function fitFont(table, label) {
    var section = containingSection(table, label), sectionMax = sectionFont(section), tableMax = maxFont(table, false);
    label.dataset.tableFontMax = String(tableMax);
    label.dataset.sectionFontMax = String(sectionMax);
    if (sectionMax >= tableMax) {
      label.style.fontSize = sectionMax + "px";
      label.dataset.fontHierarchy = "matched";
      return;
    }
    label.style.removeProperty("font-size");
    label.dataset.fontHierarchy = "review";
  }

  function syncVisibility(table, label) {
    var hidden = table.hidden || Boolean(table.closest("[hidden], [inert], .is-hidden, template"));
    if (label.hidden !== hidden) label.hidden = hidden;
  }

  function labelTable(table) {
    if (!table || !table.isConnected || table.closest("template")) return;
    // An authored heading is the title; do not add another title below its filters.
    var authored = table.dataset.tableHeading && document.getElementById(table.dataset.tableHeading);
    var report = table.closest('.ami-report-table');
    authored = authored || (report && report.querySelector(':scope > .fase3-titulo-tabela-simples'));
    if (authored) {
      var surface = table.closest('.ami-filtered-table') || tableContainer(table);
      surface.querySelectorAll(LABEL_SELECTOR).forEach(function (label) { label.remove(); });
      var preceding = surface.previousElementSibling;
      while (preceding && preceding.matches(LABEL_SELECTOR)) {
        var previous = preceding.previousElementSibling;
        preceding.remove(); preceding = previous;
      }
      if (authored.id) table.setAttribute('aria-labelledby', authored.id);
      return;
    }
    var container = tableContainer(table), anchor = blockAnchor(container), label = existingLabel(anchor);
    var stray = container.previousElementSibling;
    if (anchor !== container && stray && stray.matches(LABEL_SELECTOR)) {
      if (label) stray.remove();
      else {
        anchor.parentElement.insertBefore(stray, anchor);
        label = stray;
      }
    }
    if (!label) {
      label = document.createElement("p");
      label.className = "sicard-table-label";
      label.textContent = labelText(table);
      anchor.parentElement.insertBefore(label, anchor);
    }
    removeDuplicateLabels(label);
    if (container.parentElement.classList.contains("ami-analysis-split") &&
        !container.parentElement.classList.contains("ami-analysis-split--table-labeled")) {
      container.parentElement.classList.add("ami-analysis-split--table-labeled");
    }
    syncVisibility(table, label);
    fitFont(table, label);
  }

  function scan(root) {
    withSectionFontCache(function () { scanRoot(root); });
  }

  function scanRoot(root) {
    if (!root || root.nodeType !== 1 && root.nodeType !== 9) return;
    if (root.nodeType === 1 && root.matches("table")) labelTable(root);
    root.querySelectorAll("table").forEach(labelTable);
    if (root.nodeType === 1 && root.matches(LABEL_SELECTOR)) {
      var table = tableOf(root.nextElementSibling);
      if (table) { syncVisibility(table, root); fitFont(table, root); }
    }
    root.querySelectorAll(LABEL_SELECTOR).forEach(function (label) {
      var table = tableOf(label.nextElementSibling);
      if (table) { syncVisibility(table, label); fitFont(table, label); }
    });
  }

  function touchesTable(node) {
    var element = node && (node.nodeType === 1 ? node : node.parentElement);
    return Boolean(element && (element.closest("table") || element.matches(LABEL_SELECTOR) ||
      element.querySelector("table") || element.querySelector(LABEL_SELECTOR)));
  }

  function relevantRecord(record) {
    if (touchesTable(record.target)) return true;
    return Array.prototype.some.call(record.addedNodes, touchesTable) || Array.prototype.some.call(record.removedNodes, touchesTable);
  }

  function start() {
    scan(document);
    var observer = new MutationObserver(function (records) {
      // Uma renderização pode alterar centenas de células do mesmo bloco.
      // Meça a hierarquia tipográfica uma vez por raiz, não por mutação.
      // Conteúdo sem tabelas nem rótulos (gráficos preenchidos na rolagem, por exemplo) não muda os rótulos.
      records = records.filter(relevantRecord);
      if (!records.length) return;
      var roots = new Set();
      records.forEach(function (record) {
        if (record.type === "attributes" && record.target.nodeType === 1) {
          var changedTable = record.target.matches("table") ? record.target : record.target.closest("table");
          roots.add(changedTable || record.target);
        }
        if (record.target.nodeType === 1) {
          var section = record.target.closest("dialog, [role=dialog], section, article, .card, .ahp-subcard, details");
          if (section) roots.add(section);
        }
        record.addedNodes.forEach(function (node) { if (node.nodeType === 1) roots.add(node); });
      });
      withSectionFontCache(function () {
        roots.forEach(function (root) {
          if (!root.isConnected) return;
          var parent = root.parentElement;
          while (parent) {
            if (roots.has(parent)) return;
            parent = parent.parentElement;
          }
          scan(root);
        });
      });
    });
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "class"] });
    window.addEventListener("resize", function () { scan(document); });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { scan(document); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
