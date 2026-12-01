BEGIN;

ALTER TABLE ahp.comparacao_colaborativa_analise
    ADD COLUMN IF NOT EXISTS parcial BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS base_pesos VARCHAR(16),
    ADD COLUMN IF NOT EXISTS medida_tendencia_central VARCHAR(16),
    ADD COLUMN IF NOT EXISTS respostas_recebidas INTEGER,
    ADD COLUMN IF NOT EXISTS convidados INTEGER,
    ADD COLUMN IF NOT EXISTS calculado_em TIMESTAMPTZ;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ck_analise_base_pesos') THEN
        ALTER TABLE ahp.comparacao_colaborativa_analise
            ADD CONSTRAINT ck_analise_base_pesos CHECK (base_pesos IN ('ponderados','brutos'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ck_analise_medida_tendencia') THEN
        ALTER TABLE ahp.comparacao_colaborativa_analise
            ADD CONSTRAINT ck_analise_medida_tendencia
            CHECK (medida_tendencia_central IN ('aritmetica','geometrica','mediana','moda'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS ahp.comparacao_colaborativa_analise_peso (
    analise_id UUID NOT NULL REFERENCES ahp.comparacao_colaborativa_analise(id) ON DELETE CASCADE,
    criterio_indice SMALLINT NOT NULL,
    ranking SMALLINT NOT NULL,
    codigo VARCHAR(16) NOT NULL,
    criterio TEXT NOT NULL,
    dimensao TEXT NOT NULL DEFAULT '',
    peso_dimensao NUMERIC(14,10),
    peso_local NUMERIC(14,10),
    peso_global NUMERIC(14,10) NOT NULL,
    peso_global_minimo NUMERIC(14,10),
    peso_global_maximo NUMERIC(14,10),
    PRIMARY KEY (analise_id, criterio_indice)
);

CREATE INDEX IF NOT EXISTS idx_analise_peso_ranking
    ON ahp.comparacao_colaborativa_analise_peso(analise_id, ranking);

GRANT SELECT,INSERT,UPDATE,DELETE ON ahp.comparacao_colaborativa_analise_peso TO slt_user;

-- Colunas de resumo a partir do JSONB, que continua sendo gravado.
UPDATE ahp.comparacao_colaborativa_analise a
   SET parcial = COALESCE((a.estatisticas_analise->>'parcial')::boolean, FALSE),
       base_pesos = CASE WHEN a.metodo_agregacao IN ('pesos_por_dimensao','media_pesos_individuais')
                         THEN CASE WHEN a.estatisticas_analise->>'base_pesos' = 'brutos' THEN 'brutos' ELSE 'ponderados' END END,
       medida_tendencia_central = CASE WHEN a.estatisticas_analise->>'medida_tendencia_central' IN ('aritmetica','geometrica','mediana','moda')
                                       THEN a.estatisticas_analise->>'medida_tendencia_central' END,
       respostas_recebidas = (a.estatisticas_analise->>'respostas_recebidas')::integer,
       convidados = (a.estatisticas_analise->>'convidados')::integer,
       calculado_em = (a.estatisticas_analise->>'calculado_em')::timestamptz
 WHERE a.estatisticas_analise ?| ARRAY['parcial','base_pesos','medida_tendencia_central','respostas_recebidas','convidados','calculado_em']
    OR a.metodo_agregacao IN ('pesos_por_dimensao','media_pesos_individuais');

-- Linhas por critério das análises de pesos globais já gravadas.
INSERT INTO ahp.comparacao_colaborativa_analise_peso
    (analise_id,criterio_indice,ranking,codigo,criterio,dimensao,peso_dimensao,peso_local,
     peso_global,peso_global_minimo,peso_global_maximo)
WITH base AS (
    SELECT a.id, a.estatisticas_analise AS e, a.pesos_consolidados AS p
      FROM ahp.comparacao_colaborativa_analise a
     WHERE a.metodo_agregacao IN ('pesos_por_dimensao','media_pesos_individuais')
       AND jsonb_typeof(a.estatisticas_analise->'criterios_atribuidos') = 'array'
       AND NOT EXISTS (SELECT 1 FROM ahp.comparacao_colaborativa_analise_peso w WHERE w.analise_id = a.id)
), crit AS (
    SELECT b.id, b.e, b.p, (c.ord - 1)::int AS idx, c.val AS crit
      FROM base b, jsonb_array_elements(b.e->'criterios_atribuidos') WITH ORDINALITY AS c(val, ord)
), norm AS (
    SELECT c.*,
           (SELECT k.value FROM jsonb_each_text(c.crit) k
             WHERE lower(translate(k.key,'áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ','aaaaaeeeeiiiiooooouuuucaaaaaeeeeiiiiooooouuuuc')) = 'criterio' LIMIT 1) AS n_criterio,
           (SELECT k.value FROM jsonb_each_text(c.crit) k
             WHERE lower(translate(k.key,'áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ','aaaaaeeeeiiiiooooouuuucaaaaaeeeeiiiiooooouuuuc')) = 'nome' LIMIT 1) AS n_nome,
           COALESCE((SELECT btrim(k.value) FROM jsonb_each_text(c.crit) k
             WHERE btrim(lower(translate(k.key,'áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ','aaaaaeeeeiiiiooooouuuucaaaaaeeeeiiiiooooouuuuc')))
                   IN ('dimensao','dimensao de criterio','dimensao de criterios') LIMIT 1), '') AS dim,
           (c.p->>c.idx)::numeric AS pg
      FROM crit c
     WHERE (c.p->>c.idx) IS NOT NULL
), rk AS (
    SELECT n.*,
           COALESCE(
               (SELECT (o.ord)::int FROM jsonb_array_elements_text(
                    CASE WHEN jsonb_typeof(n.e->'ordem_ranking') = 'array' THEN n.e->'ordem_ranking' ELSE '[]'::jsonb END
                ) WITH ORDINALITY AS o(val, ord) WHERE o.val::int = n.idx LIMIT 1),
               row_number() OVER (PARTITION BY n.id ORDER BY n.pg DESC, n.idx)) AS pos
      FROM norm n
)
SELECT r.id, r.idx, r.pos, 'CT' || (r.idx + 1),
       COALESCE(NULLIF(r.n_criterio, ''), NULLIF(r.n_nome, ''), 'Critério ' || (r.idx + 1)),
       r.dim,
       CASE WHEN r.e ? 'pesos_locais' AND r.e ? 'pesos_dimensoes'
            THEN (r.e->'pesos_dimensoes'->>r.dim)::numeric END,
       CASE WHEN r.e ? 'pesos_locais' AND r.e ? 'pesos_dimensoes'
            THEN (r.e->'pesos_locais'->>r.idx)::numeric END,
       r.pg,
       (r.e->'faixas_pesos_individuais'->r.idx->>'minimo')::numeric,
       (r.e->'faixas_pesos_individuais'->r.idx->>'maximo')::numeric
  FROM rk r;

-- Análise parcial nunca é homologada.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ck_analise_parcial_nao_homologada') THEN
        ALTER TABLE ahp.comparacao_colaborativa_analise
            ADD CONSTRAINT ck_analise_parcial_nao_homologada CHECK (NOT (parcial AND status = 'homologada'));
    END IF;
END $$;

-- Pesos vigentes (homologados) de cada julgamento, para consumo por outros serviços.
CREATE OR REPLACE VIEW ahp.vw_pesos_homologados AS
SELECT amb.id AS ambiente_id, a.id AS analise_id, a.codigo AS codigo_analise,
       a.homologado_em, a.homologado_por, a.base_pesos, a.medida_tendencia_central,
       w.criterio_indice, w.ranking, w.codigo, w.criterio, w.dimensao,
       w.peso_dimensao, w.peso_local, w.peso_global
  FROM ahp.comparacao_colaborativa_ambiente amb
  JOIN ahp.comparacao_colaborativa_analise a
    ON a.id = amb.analise_homologada_id AND a.status = 'homologada'
  JOIN ahp.comparacao_colaborativa_analise_peso w ON w.analise_id = a.id;

GRANT SELECT ON ahp.vw_pesos_homologados TO slt_user;

COMMIT;