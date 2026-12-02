BEGIN;

CREATE TABLE IF NOT EXISTS ahp.comparacao_colaborativa_exogeno (
    ambiente_id UUID NOT NULL REFERENCES ahp.comparacao_colaborativa_ambiente(id) ON DELETE CASCADE,
    resposta_id UUID NOT NULL REFERENCES ahp.comparacao_colaborativa_resposta(id) ON DELETE RESTRICT,
    origem_id UUID NOT NULL REFERENCES ahp.comparacao_colaborativa_ambiente(id) ON DELETE RESTRICT,
    sequencia INTEGER NOT NULL CHECK (sequencia > 0),
    resposta JSONB NOT NULL,
    incluido_por UUID NOT NULL,
    incluido_em TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ambiente_id, resposta_id),
    UNIQUE (ambiente_id, sequencia),
    CHECK (ambiente_id <> origem_id)
);

GRANT SELECT, INSERT, UPDATE, DELETE ON ahp.comparacao_colaborativa_exogeno TO slt_user;

COMMIT;
