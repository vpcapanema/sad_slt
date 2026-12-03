BEGIN;

-- ANL identifica a análise do julgamento; o segmento seguinte identifica o tipo de cálculo:
-- ANL-PAR (parcial) ou ANL-FNL (final). O identificador já existente é preservado.
UPDATE ahp.comparacao_colaborativa_analise
   SET codigo = 'ANL-' || CASE WHEN parcial THEN 'PAR' ELSE 'FNL' END || '-' || substr(codigo, 5)
 WHERE codigo ~ '^ANL-[0-9A-F]+$';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_analise_codigo_tipo_calculo') THEN
        ALTER TABLE ahp.comparacao_colaborativa_analise
            ADD CONSTRAINT ck_analise_codigo_tipo_calculo
            CHECK (codigo ~ CASE WHEN parcial THEN '^ANL-PAR-[0-9A-F]+$' ELSE '^ANL-FNL-[0-9A-F]+$' END);
    END IF;
END $$;

COMMIT;
