BEGIN;

CREATE SEQUENCE IF NOT EXISTS ahp.relatorio_parcial_numero_seq;
CREATE SEQUENCE IF NOT EXISTS ahp.relatorio_final_numero_seq;

CREATE TABLE IF NOT EXISTS ahp.comparacao_colaborativa_relatorio (
    codigo TEXT PRIMARY KEY,
    parcial BOOLEAN NOT NULL,
    analise_id UUID REFERENCES ahp.comparacao_colaborativa_analise(id) ON DELETE SET NULL,
    analise_codigo VARCHAR(64) NOT NULL,
    emitido_em TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (codigo ~ CASE WHEN parcial THEN '^RP-[0-9]{6,}$' ELSE '^RF-[0-9]{6,}$' END)
);

CREATE INDEX IF NOT EXISTS idx_relatorio_ahp_analise
    ON ahp.comparacao_colaborativa_relatorio(analise_id, emitido_em DESC);

GRANT SELECT, INSERT ON ahp.comparacao_colaborativa_relatorio TO slt_user;
GRANT USAGE ON SEQUENCE ahp.relatorio_parcial_numero_seq, ahp.relatorio_final_numero_seq TO slt_user;

COMMIT;
