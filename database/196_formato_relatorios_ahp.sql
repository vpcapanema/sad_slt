BEGIN;

-- PDF e CSV da mesma análise compartilham a numeração RP/RF; o formato identifica o arquivo emitido.
ALTER TABLE ahp.comparacao_colaborativa_relatorio
    ADD COLUMN IF NOT EXISTS formato VARCHAR(8) NOT NULL DEFAULT 'pdf';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'comparacao_colaborativa_relatorio_formato_check') THEN
        ALTER TABLE ahp.comparacao_colaborativa_relatorio
            ADD CONSTRAINT comparacao_colaborativa_relatorio_formato_check CHECK (formato IN ('pdf', 'csv'));
    END IF;
END $$;

COMMIT;
