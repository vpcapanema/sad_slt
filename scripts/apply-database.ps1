# SLT — aplica/reaplica schema no container PostgreSQL/PostGIS dedicado (slt_postgres)
#
# Uso:
#   .\scripts\start-db.ps1          # sobe container (schema na 1a vez)
#   .\scripts\apply-database.ps1    # reaplica schema se necessario
#   .\scripts\apply-database.ps1 -OnlyMigration 052_ambientes_geoprocessamento_usuario.sql
#
# Variaveis (opcionais):
#   SLT_PG_CONTAINER    default slt_postgres
#   SLT_PGHOST          default 127.0.0.1
#   SLT_PGPORT          default 5434
#   SLT_PGUSER          default slt_user
#   SLT_PGPASSWORD      default slt_pass (dev)
#   SLT_DB_NAME         default slt_db

param(
    [string[]]$OnlyMigration
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$DbDir = Join-Path $Root "database"
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile -Encoding UTF8) {
        if ($line -notmatch '^\s*#' -and $line -match '^\s*([^=]+)=(.*)$') {
            $name = $Matches[1].Trim()
            $value = $Matches[2].Trim().Trim('"').Trim("'")
            if (-not (Test-Path "Env:$name")) { Set-Item "Env:$name" $value }
        }
    }
}

$Container = if ($env:SLT_PG_CONTAINER) { $env:SLT_PG_CONTAINER } else { "slt_postgres" }
$HostAddr = if ($env:SLT_PGHOST) { $env:SLT_PGHOST } else { "127.0.0.1" }
$Port = if ($env:SLT_PGPORT) { $env:SLT_PGPORT } else { "5434" }
$DbUser = if ($env:SLT_PGUSER) { $env:SLT_PGUSER } else { "slt_user" }
$DbPass = if ($env:SLT_PGPASSWORD) { $env:SLT_PGPASSWORD } else { "slt_pass" }
$DbName = if ($env:SLT_DB_NAME) { $env:SLT_DB_NAME } else { "slt_db" }

if ($env:SLT_USE_SIGMA_POSTGRES -eq "true") {
    $sltUser = [Uri]::EscapeDataString($env:SIGMA_POSTGRES_USER)
    $sltPassword = [Uri]::EscapeDataString($env:SIGMA_POSTGRES_PASSWORD)
    $sltSslMode = [Uri]::EscapeDataString($env:SIGMA_POSTGRES_SSLMODE)
    $env:SLT_DATABASE_URL = "postgresql://${sltUser}:${sltPassword}@$($env:SIGMA_POSTGRES_HOST):$($env:SIGMA_POSTGRES_PORT)/slt_db?sslmode=${sltSslMode}"
}

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "  >> $Message" -ForegroundColor Cyan
}

function Write-Ok([string]$Message) {
    Write-Host "     OK  $Message" -ForegroundColor Green
}

function Write-Err([string]$Message) {
    Write-Host "     XX  $Message" -ForegroundColor Red
}

function Test-ContainerRunning([string]$Name) {
    $running = docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -eq $Name }
    return [bool]$running
}

function Test-SchemaReady([string]$Query) {
    $query = $Query
    if ($env:SLT_DATABASE_URL) {
        $env:SLT_MIGRATION_QUERY = $query
        $python = Join-Path $Root ".venv\Scripts\python.exe"
        $previousErrorActionPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $output = @(& $python -c 'import os, psycopg; c=psycopg.connect(os.environ[''SLT_DATABASE_URL'']); r=c.execute(os.environ[''SLT_MIGRATION_QUERY'']).fetchone()[0]; c.close(); print(''t'' if str(r).lower() in (''t'',''true'',''1'') else ''f'')' 2>&1)
            $exitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previousErrorActionPreference
            Remove-Item Env:SLT_MIGRATION_QUERY -ErrorAction SilentlyContinue
        }
        if ($exitCode -ne 0) {
            $detail = ($output | Select-Object -Last 1 | Out-String).Trim()
            throw "Falha ao conectar ao PostgreSQL remoto: $detail"
        }
        return (($output | Select-Object -Last 1).ToString().Trim() -eq "t")
    }
    if (Test-ContainerRunning $Container) {
        $result = docker exec $Container psql -U $DbUser -d $DbName -At -c $query 2>$null
        return ($LASTEXITCODE -eq 0 -and ($result | Select-Object -Last 1) -eq "t")
    }
    if (Get-Command psql -ErrorAction SilentlyContinue) {
        $prev = $env:PGPASSWORD
        $env:PGPASSWORD = $DbPass
        try {
            $result = & psql -h $HostAddr -p $Port -U $DbUser -d $DbName -At -c $query 2>$null
            return ($LASTEXITCODE -eq 0 -and ($result | Select-Object -Last 1) -eq "t")
        } finally {
            if ($null -ne $prev) { $env:PGPASSWORD = $prev } else { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
        }
    }
    return $false
}

function Invoke-SigmaPolicyMigration {
    $python = Join-Path $Root ".venv\Scripts\python.exe"
    $previousDsn = $env:SLT_DATABASE_URL
    try {
        if (-not $env:SLT_DATABASE_URL) {
            $encodedUser = [Uri]::EscapeDataString($DbUser)
            $encodedPassword = [Uri]::EscapeDataString($DbPass)
            $env:SLT_DATABASE_URL = "postgresql://${encodedUser}:${encodedPassword}@${HostAddr}:${Port}/${DbName}"
        }
        & $python (Join-Path $Root "scripts\sincronizar_usuarios_sigma.py") --migrar
        if ($LASTEXITCODE -ne 0) { throw "Falha ao aplicar migration 167 e sincronizar usuarios SIGMA" }
    } finally {
        if ($null -ne $previousDsn) { $env:SLT_DATABASE_URL = $previousDsn }
        else { Remove-Item Env:SLT_DATABASE_URL -ErrorAction SilentlyContinue }
    }
}

function Invoke-DockerPsqlFile {
    param(
        [string]$ContainerName,
        [string]$Database,
        [string]$FilePath,
        [string]$User
    )

    if ((Split-Path -Leaf $FilePath) -eq "167_referenciar_perfis_sigma.sql") {
        Invoke-SigmaPolicyMigration
        return
    }
    Get-Content -Raw -Encoding UTF8 $FilePath | docker exec -i $ContainerName psql -U $User -d $Database -v ON_ERROR_STOP=1
    if ($LASTEXITCODE -ne 0) { throw "docker psql falhou ($FilePath)" }
}

function Invoke-PsqlFile {
    param(
        [string]$Database,
        [string]$FilePath
    )

    if ((Split-Path -Leaf $FilePath) -eq "167_referenciar_perfis_sigma.sql") {
        Invoke-SigmaPolicyMigration
        return
    }
    $prev = $env:PGPASSWORD
    $env:PGPASSWORD = $DbPass
    try {
        & psql -h $HostAddr -p $Port -U $DbUser -d $Database -v ON_ERROR_STOP=1 -f $FilePath
        if ($LASTEXITCODE -ne 0) { throw "psql falhou ($FilePath)" }
    } finally {
        if ($null -ne $prev) { $env:PGPASSWORD = $prev } else { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
    }
}

Write-Host ""
Write-Host "========================================" -ForegroundColor White
Write-Host "  SLT - Aplicar schema PostgreSQL" -ForegroundColor White
Write-Host "========================================" -ForegroundColor White
Write-Host "  Container: $Container  Host: ${HostAddr}:$Port  Banco: $DbName" -ForegroundColor DarkGray

$migrations = @(
    "002_schema_cadastro_auditoria.sql",
    "003_schema_ahp_objetos.sql",
    "004_schema_ahp_analises.sql",
    "005_schema_multicriterio.sql",
    "006_drop_old_analises.sql",
    "007_schema_demandas_aprovadas.sql",
    "008_move_dom_status_objeto.sql",
    "009_schema_hierarquizacao_demandas.sql",
    "010_rename_demandas_aprovadas.sql",
    "011_schema_geo.sql",
    "012_schema_hierarquia_demandas.sql",
    "013_indicadores_projeto.sql",
    "014_cadastro_hierarquia.sql",
    "015_colapso_demandas.sql",
    "016_tipo_demanda_ahp.sql",
    "017_seed_planos_estrategicos.sql",
    "018_representante_plano_programa.sql",
    "019_vinculo_institucional_opcional.sql",
    "020_formulario_cadastro_completo.sql",
    "021_seed_outros_hierarquia.sql",
    "022_criado_por_representante_not_null.sql",
    "023_dom_status_demanda_transicao.sql",
    "024_status_camadas_transicao.sql",
    "025_outros_abrangencia_estado.sql",
    "026_config_portfolio_grupo_tipo.sql",
    "027_config_tema_objetivo.sql",
    "028_config_area_fenomeno.sql",
    "029_config_subconjunto.sql",
    "030_status_fases.sql",
    "031_config_universo_objetos.sql",
    "032_config_alertas_conceituais.sql",
    "033_config_pacote_fase.sql",
    "034_comparacao_colaborativa.sql",
    "035_config_arquivos_fase.sql",
    "036_config_denominacao.sql",
    "037_schema_geoprocessamento.sql",
    "038_persistencia_conteudo_geoespacial.sql",
    "039_biblioteca_camadas_homologadas.sql",
    "040_separacao_fisica_camadas.sql",
    "041_idempotencia_importacao.sql",
    "042_fluxo_fases_hierarquizacao.sql",
    "043_fase1_fatiamento_relatorio.sql",
    "044_fase3_persistencia.sql",
    "045_modelos_geoprocessamento.sql",
    "046_regras_classificacao_fase1.sql",
    "047_fase1_fontes_produto.sql",
    "048_cavidade_maxima_risco.sql",
    "049_unificar_classificacao_cavidades.sql",
    "050_bem_tombado_restricao.sql",
    "051_classificacao_binaria_fase1.sql",
    "052_ambientes_geoprocessamento_usuario.sql",
    "053_catalogo_geoespacial_portal.sql",
    "054_seed_servicos_publicos_portal.sql",
    "055_seed_mapbiomas_portal.sql",
    "056_geom_aceita_z.sql",
    "057_classe_modelagem_atributo_objeto.sql",
    "058_projeto_vigencia_recursos.sql",
    "059_drop_schemas_legados.sql",
    "060_remove_hierarq_apta.sql",
    "061_dominio_atributos_objeto.sql",
    "062_remove_dependencias_atributo_cadastral.sql",
    "063_padroniza_nomes_atributos_objeto.sql",
    "064_unidade_atributos_ordinais.sql",
    "065_estrutura_valores_atributos_fase3.sql",
    "066_clareza_bases_estimativas.sql",
    "067_escalas_ordinais_projeto.sql",
    "068_escalas_ordinais_plano_programa.sql",
    "069_envio_cadastro_em_avaliacao.sql",
    "070_vinculo_objeto.sql",
    "071_reprovacao_demanda.sql",
    "072_campos_cadastrais_nativos.sql",
    "073_alinhar_rotulos_formulario_cadastro.sql",
    "074_backfill_atributos_cadastrais_seed_teste.sql",
    "075_niveis_prefixo_valores_nativos.sql",
    "076_consolidacao_colaborativa.sql",
    "077_integridade_fluxo_colaborativo_ahp.sql",
    "078_arquivo_excel_matriz_criterios_premissas.sql",
    "079_excel_original_hierarquizacao.sql",
    "080_integridade_referencias_colaborativas.sql",
    "081_fk_config_hierarquizacao_origem.sql",
    "082_relatorios_fase2_fase3_consolidado.sql",
    "083_migrar_comparacao_colaborativa_hierarquizacao.sql",
    "084_origem_config_multicriterio_colaborativa.sql",
    "085_biblioteca_homologada_editavel.sql",
    "086_reparar_hierarquizacao_ambiente_colaborativo.sql",
    "087_dominio_status_hierarquizacao.sql",
    "088_excel_original_ambiente_colaborativo.sql",
    "089_remover_excel_original_hierarquizacao.sql",
    "090_ciclo_vida_resposta_colaborativa.sql",
    "091_analises_respostas_colaborativas.sql",
    "092_backfill_fases_a_executar.sql",
    "093_remover_vegetacao_nativa_fase1.sql",
    "094_alinhar_regras_fase1_ao_arcabouco.sql",
    "095_backfill_coordenadas_objetos_hierarquizacao.sql",
    "096_uc_municipal_fase1.sql",
    "097_completar_biblioteca_homologada_editavel.sql",
    "098_base_legal_areas_contaminadas.sql",
    "100_padronizar_geometria_sirgas2000.sql",
    "101_backfill_crs_sirgas2000.sql",
    "102_sei_integracao_credencial.sql",
    "103_analise_demanda.sql",
    "104_categorias_extracao_atributos.sql",
    "105_ciclo_vida_arquivos_geoespaciais.sql",
    "106_base_municipal.sql",
    "107_sei_documento.sql",
    "109_extracao_atributos_pacote.sql",
    "110_sei_processamento_estruturado.sql",
    "111_rais_indicadores_municipais.sql",
    "112_infosiga_microdados_localizacao.sql",
    "113_corrigir_rais_indicadores_municipais.sql",
    "114_infosiga_indicadores_municipais.sql",
    "115_restaurar_planos_estrategicos.sql",
    "116_corrigir_catalogo_zee_ugrhi.sql",
    "117_demanda_arquivo_geometria_upload.sql",
    "120_projeto_geometria_historico.sql",
    "121_geometria_plano_programa.sql",
    "122_remover_tabelas_geoprocessamento_obsoletas.sql",
    "123_saidas_geoespaciais_storage.sql",
    "125_original_geometria_storage.sql",
    "127_autoria_obrigatoria_novas_demandas.sql",
    "128_autoria_atualizacao_sei.sql",
    "129_autoria_sessao_sei.sql",
    "130_separar_auditoria_decisao.sql",
    "131_geometria_historico_storage_metadata.sql",
    "132_solicitacao_complementacao_demanda.sql",
    "133_avaliacao_geometria_historico.sql",
    "136_corrigir_contrato_exportacao_seed.sql",
    "137_email_convites_colaborativos.sql",
    "138_token_acesso_julgamento.sql",
    "139_centralizar_destinos_saidas_storage.sql",
    "140_solicitacoes_complementacao_tipos.sql",
    "141_dominio_adversidades.sql",
    "142_vinculos_camadas_adversidades.sql",
    "146_dom_status_demanda_complementacao_hierarquizacao.sql",
    "147_nome_julgamento.sql",
    "148_dimensoes_criterios_pli.sql",
    "149_reconciliar_demandas_hierarquizacao_concluida.sql",
    "150_reverter_homologacao_hierarquizacao.sql",
    "151_matrizes_criterios_independentes.sql",
    "152_julgamentos_apenas_fase3.sql",
    "153_central_pendencias.sql",
    "154_pendencias_registradas_nao_notificadas.sql",
    "155_versoes_parecer_complementacao.sql"
    "156_data_analise_parecer.sql",
    "157_status_homologada_publicada.sql",
    "160_preservar_superficies_ao_excluir_hierarquizacao.sql",
    "161_nomes_elementos_storage.sql",
    "164_representante_institucional.sql",
    "166_politica_usuarios_sicard.sql",
    "167_referenciar_perfis_sigma.sql",
    "168_nomes_usuario_perfil.sql",
    "169_permissoes_operacao_sicard.sql",
    "170_configuracao_email_convite.sql",
    "171_assinatura_email_convites.sql",
    "172_pesquisa_experiencia_sicard.sql",
    "173_escala_pesquisa_experiencia.sql",
    "175_escopo_pesquisa_experiencia.sql",
    "176_tipo_pesquisa_experiencia.sql",
    "177_lista_colaboradores_julgamento.sql",
    "178_hierarquizacao_pesquisa_experiencia.sql",
    "179_cadencia_email.sql",
    "180_modo_comparacao_julgamento.sql",
    "181_matriz_integral_julgamento.sql",
    "182_julgamento_dimensoes.sql",
    "183_inscricoes_publicas_ahp.sql",
    "184_fila_publica_ahp.sql",
    "185_exclusao_inscricoes_publicas_ahp.sql",
    "186_divulgacao_link_publico_ahp.sql",
    "187_exclusao_destinatarios_divulgacao_ahp.sql",
    "188_lembretes_automaticos_ahp.sql",
    "189_listas_reutilizaveis_divulgacao_ahp.sql",
    "190_notificacoes_lembretes_ahp.sql",
    "191_instituicao_destinatarios_ahp.sql",
    "192_rascunhos_email_ahp.sql",
    "193_pesos_globais_analise_tabela.sql",
    "194_julgadores_exogenos.sql",
    "195_emissoes_relatorios_ahp.sql",
    "196_formato_relatorios_ahp.sql",
    "197_codigo_tipo_analise_ahp.sql"
)

if ($OnlyMigration) {
    $unknownMigrations = $OnlyMigration | Where-Object { $_ -notin $migrations }
    if ($unknownMigrations) {
        throw "Migration desconhecida: $($unknownMigrations -join ', ')"
    }
    $migrations = $migrations | Where-Object { $_ -in $OnlyMigration }
}

if (-not $OnlyMigration) {
    $latestSchemaQuery = "SELECT CASE WHEN to_regclass('ahp.comparacao_colaborativa_analise') IS NOT NULL THEN 't' ELSE 'f' END;"
    $schema090Query = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_resposta' AND column_name='status') THEN 't' ELSE 'f' END;"
    $schema089Query = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='arquivo_excel_matriz_criterios_premissas') AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='hierarquizacao_demandas' AND table_name='hierarquizacao_portfolio' AND column_name='arquivo_excel_matriz_criterios_premissas') THEN 't' ELSE 'f' END;"
    $schema088Query = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='arquivo_excel_matriz_criterios_premissas') THEN 't' ELSE 'f' END;"
    $schema087Query = "SELECT CASE WHEN to_regclass('hierarquizacao_demandas.dom_status_hierarquizacao') IS NOT NULL AND to_regclass('hierarquizacao_demandas.dom_status_hierarquizacao_transicao') IS NOT NULL THEN 't' ELSE 'f' END;"
    $schema085Query = "SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='trg_gp_homologada_snapshot_imutavel' AND NOT tgisinternal) AND has_table_privilege('slt_user','geoprocessamento.camada_homologada','UPDATE,DELETE') THEN 't' ELSE 'f' END;"
    $schema084Query = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='config_avulsa_id') THEN 't' ELSE 'f' END;"
    $collaborativeSchemaQuery = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='hierarquizacao_id') THEN 't' ELSE 'f' END;"
    $priorSchemaQuery = "SELECT CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='projeto' AND column_name='motivo_reprovacao') THEN 't' ELSE 'f' END;"
    $coreSchemaQuery = "SELECT CASE WHEN to_regclass('demandas.projeto') IS NOT NULL OR to_regclass('ahp.config_multicriterio_portfolio') IS NOT NULL THEN 't' ELSE 'f' END;"

    if (Test-SchemaReady $latestSchemaQuery) {
        Write-Ok "Schema ja esta na migration 091; nenhuma migration sera reaplicada"
        $migrations = @()
        if (-not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_relatorio') IS NOT NULL;")) {
            $migrations += "195_emissoes_relatorios_ahp.sql"
            Write-Ok "Numeracao dos relatorios AHP pendente; aplicando migration 195"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_relatorio' AND column_name='formato');")) {
            $migrations += "196_formato_relatorios_ahp.sql"
            Write-Ok "Formato dos relatorios AHP pendente; aplicando migration 196"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ck_analise_codigo_tipo_calculo');")) {
            $migrations += "197_codigo_tipo_analise_ahp.sql"
            Write-Ok "Codigo do tipo das analises AHP pendente; aplicando migration 197"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_exogeno') IS NOT NULL;")) {
            $migrations += "194_julgadores_exogenos.sql"
            Write-Ok "Julgadores exogenos pendentes; aplicando migration 194"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_email') IS NOT NULL;")) {
            $migrations += "137_email_convites_colaborativos.sql"
            Write-Ok "Historico de emails dos julgamentos pendente; aplicando migration 137"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='token_acesso');")) {
            $migrations += "138_token_acesso_julgamento.sql"
            Write-Ok "Token de acesso dos julgamentos pendente; aplicando migration 138"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('dominios.categoria_extracao_atributos') IS NOT NULL;")) {
            $migrations += "104_categorias_extracao_atributos.sql"
            Write-Ok "Dicionario de categorias pendente; aplicando migration 104"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('geoprocessamento.arquivo_resultado') IS NOT NULL;")) {
            $migrations += "105_ciclo_vida_arquivos_geoespaciais.sql"
            Write-Ok "Ciclo de vida de arquivos pendente; aplicando migration 105"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('base_municipal.observacao') IS NOT NULL;")) {
            $migrations += "106_base_municipal.sql"
            Write-Ok "Base municipal pendente; aplicando migration 106"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('geoprocessamento.extracao_atributos') IS NOT NULL;")) {
            $migrations += "109_extracao_atributos_pacote.sql"
            Write-Ok "Pacote da extracao de atributos pendente; aplicando migration 109"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('integracoes.sei_documento') IS NOT NULL;")) {
            $migrations += "107_sei_documento.sql"
            Write-Ok "Repositorio de PDFs do SEI pendente; aplicando migration 107"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='integracoes' AND table_name='sei_documento' AND column_name='analise');")) {
            $migrations += "110_sei_processamento_estruturado.sql"
            Write-Ok "Processamento estruturado do SEI pendente; aplicando migration 110"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('rais.indicador_municipal') IS NOT NULL;")) {
            $migrations += "111_rais_indicadores_municipais.sql"
            Write-Ok "Indicadores municipais da RAIS pendentes; aplicando migration 111"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('infosiga.sinistro') IS NOT NULL;")) {
            $migrations += "112_infosiga_microdados_localizacao.sql"
            Write-Ok "Microdados e localizacao do InfoSiga pendentes; aplicando migration 112"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM demandas.plano WHERE codigo IN ('PLANO-PLI','PLANO-PEF') HAVING count(*) = 2);")) {
            $migrations += "115_restaurar_planos_estrategicos.sql"
            Write-Ok "Planos estrategicos PLI/PEF ausentes; aplicando migration 115"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('demandas.demanda_arquivo_geometria_upload') IS NOT NULL OR to_regclass('demandas.projeto_geometria_historico') IS NOT NULL;")) {
            $migrations += "117_demanda_arquivo_geometria_upload.sql"
            Write-Ok "Arquivo original de geometria de demanda pendente; aplicando migration 117"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('demandas.projeto_geometria_historico') IS NOT NULL;")) {
            $migrations += "120_projeto_geometria_historico.sql"
            Write-Ok "Historico de geometrias de demanda pendente; aplicando migration 120"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='programa' AND column_name='geometria');")) {
            $migrations += "121_geometria_plano_programa.sql"
            Write-Ok "Geometria de plano e programa pendente; aplicando migration 121"
        }
        if (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema='geoprocessamento' AND table_name IN ('camada_feicao','camada_vetor','camada_raster','mensagem_execucao','execucao_etapa','produto_homologado_fase1'));" ) {
            $migrations += "122_remover_tabelas_geoprocessamento_obsoletas.sql"
            Write-Ok "Estruturas obsoletas de geoprocessamento pendentes; aplicando migration 122"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='geoprocessamento' AND table_name='camada_processada' AND column_name='storage_caminho');")) {
            $migrations += "123_saidas_geoespaciais_storage.sql"
            Write-Ok "Destino de saidas no Storage pendente; aplicando migration 123"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='projeto_geometria_historico' AND column_name='storage_caminho');")) {
            $migrations += "125_original_geometria_storage.sql"
            Write-Ok "Originais de demandas no Storage pendente; aplicando migration 125"
        }
        if (-not (Test-SchemaReady "SELECT count(*) = 3 FROM pg_trigger t JOIN pg_class r ON r.oid=t.tgrelid JOIN pg_namespace n ON n.oid=r.relnamespace WHERE n.nspname='demandas' AND t.tgname IN ('trg_plano_exigir_autor_criacao','trg_programa_exigir_autor_criacao','trg_projeto_exigir_autor_criacao');")) {
            $migrations += "127_autoria_obrigatoria_novas_demandas.sql"
            Write-Ok "Autoria obrigatoria de demandas pendente; aplicando migration 127"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='demandas' AND p.proname='fn_exigir_autor_criacao' AND (pg_get_functiondef(p.oid) LIKE '%NEW.atualizado_por :=%' OR obj_description(p.oid, 'pg_proc') = '129: autoria da sessão ativa na criação'))")) {
            $migrations += "128_autoria_atualizacao_sei.sql"
            Write-Ok "Migração 128 pendente: autoria de atualização SEI."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='demandas' AND p.proname='fn_exigir_autor_criacao' AND obj_description(p.oid, 'pg_proc') = '129: autoria da sessão ativa na criação')")) {
            $migrations += "129_autoria_sessao_sei.sql"
            Write-Ok "Migração 129 pendente: autoria da sessão ativa."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='demandas' AND p.proname='fn_touch_atualizado_em' AND obj_description(p.oid, 'pg_proc') = '130: decisões separadas de edição cadastral')")) {
            $migrations += "130_separar_auditoria_decisao.sql"
            Write-Ok "Migração 130 pendente: separar decisão e edição."
        }
        if (-not (Test-SchemaReady "SELECT count(*) = 2 FROM pg_constraint c JOIN pg_class r ON r.oid=c.conrelid JOIN pg_namespace n ON n.oid=r.relnamespace WHERE n.nspname='demandas' AND r.relname='projeto_geometria_historico' AND c.conname IN ('ck_projeto_geometria_historico_arquivo_completo','ck_projeto_geometria_historico_arquivo_por_origem') AND obj_description(c.oid, 'pg_constraint') LIKE '131:%'")) {
            $migrations += "131_geometria_historico_storage_metadata.sql"
            Write-Ok "Migração 131 pendente: originais de geometria exclusivamente no Storage."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM demandas.dom_status_demanda WHERE codigo='analise_aguardando_complementacao' AND ativo) AND EXISTS (SELECT 1 FROM demandas.dom_status_demanda_transicao WHERE status_origem='analise_aguardando_complementacao' AND status_destino='analise_em_avaliacao' AND via_aprovar=FALSE);")) {
            $migrations += "132_solicitacao_complementacao_demanda.sql"
            Write-Ok "Migração 132 pendente: complementação da análise e retorno à avaliação."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='analise_demanda' AND column_name='avaliacao_geometria') AND EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_class r ON r.oid=c.conrelid JOIN pg_namespace n ON n.oid=r.relnamespace WHERE n.nspname='demandas' AND r.relname='projeto_geometria_historico' AND c.conname='ck_projeto_geometria_historico_origem' AND pg_get_constraintdef(c.oid) LIKE '%nao_identificada%');")) {
            $migrations += "133_avaliacao_geometria_historico.sql"
            Write-Ok "Migração 133 pendente: avaliação informativa e origem histórica indeterminada."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('geoprocessamento.arquivo_resultado') AND conname='ck_arquivo_resultado_destino' AND (obj_description(oid, 'pg_constraint') LIKE '139:%' OR obj_description(oid, 'pg_constraint') LIKE '161:%'));")) {
            $migrations += "139_centralizar_destinos_saidas_storage.sql"
            Write-Ok "Migration 139 pendente: destinos de saida agrupados por contexto."
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('geoprocessamento.nome_storage') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('geoprocessamento.arquivo_resultado') AND conname='ck_arquivo_resultado_destino' AND obj_description(oid, 'pg_constraint') LIKE '161:%');")) {
            $migrations += "161_nomes_elementos_storage.sql"
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='solicitacao_complementacao_demanda' AND column_name='categorias_salvas');")) {
            $migrations += "140_solicitacoes_complementacao_tipos.sql"
            Write-Ok "Migration 140 pendente: solicitacoes dos tres tipos de complementacao."
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('dominios.tipo_adversidade') IS NOT NULL AND to_regclass('dominios.familia_adversidade') IS NOT NULL;")) {
            $migrations += "141_dominio_adversidades.sql"
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('dominios.camada_adversidade') IS NOT NULL;")) {
            $migrations += "142_vinculos_camadas_adversidades.sql"
            Write-Ok "Migration 141 pendente: dominio de familias e tipos de adversidade."
        }
        if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM demandas.dom_status_demanda WHERE codigo='hierarq_aguardando_complementacao' AND fase='hierarquizacao' AND ativo) AND EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='solicitacao_complementacao_demanda' AND column_name='notificacao') AND (SELECT count(*)=3 FROM demandas.dom_status_demanda_transicao WHERE via_aprovar AND (status_origem,status_destino) IN (('analise_aprovada','hierarq_aguardando_complementacao'),('hierarq_em_andamento','hierarq_aguardando_complementacao'),('hierarq_aguardando_complementacao','hierarq_em_andamento')));")) {
            $migrations += "146_dom_status_demanda_complementacao_hierarquizacao.sql"
            Write-Ok "Migration 146 pendente: complementacao de atributos na hierarquizacao e notificacao."
        }
        if (-not (Test-SchemaReady "SELECT to_regclass('dominios.criterio') IS NOT NULL AND EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='dominios' AND table_name='categoria_extracao_atributos' AND column_name='grupo_conceitual');")) {
            $migrations += "148_dimensoes_criterios_pli.sql"
            Write-Ok "Migration 148 pendente: dimensoes e criterios do PLI."
        }
    } elseif (Test-SchemaReady $schema090Query) {
        Write-Ok "Schema ja esta na migration 090; aplicando somente migrations pendentes (>= 091)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 91 }
    } elseif (Test-SchemaReady $schema089Query) {
        Write-Ok "Schema ja esta na migration 089; aplicando somente migrations pendentes (>= 090)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 90 }
    } elseif (Test-SchemaReady $schema088Query) {
        Write-Ok "Schema ja esta na migration 088; aplicando somente migrations pendentes (>= 089)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 89 }
    } elseif (Test-SchemaReady $schema087Query) {
        Write-Ok "Schema ja esta na migration 087; aplicando somente migrations pendentes (>= 088)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 88 }
    } elseif (Test-SchemaReady $schema085Query) {
        Write-Ok "Schema ja esta na migration 085; aplicando somente migrations pendentes (>= 086)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 86 }
    } elseif (Test-SchemaReady $schema084Query) {
        Write-Ok "Schema ja esta na migration 084; aplicando somente migrations pendentes (>= 085)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 85 }
    } elseif (Test-SchemaReady $collaborativeSchemaQuery) {
        Write-Ok "Schema ja esta na migration 083; aplicando somente migrations pendentes (>= 084)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 84 }
    } elseif (Test-SchemaReady $priorSchemaQuery) {
        Write-Ok "Schema ja esta na migration 071; aplicando somente migrations pendentes (>= 072)"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 72 }
    } elseif (Test-SchemaReady $coreSchemaQuery) {
        Write-Ok "Schema legado ja esta atualizado; migrations 002-036 serao ignoradas"
        $migrations = $migrations | Where-Object { [int]$_.Substring(0, 3) -ge 37 }
    }
}

if (-not $OnlyMigration -and "179_cadencia_email.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('public.sicard_email_cadencia') IS NOT NULL;")) {
    $migrations += "179_cadencia_email.sql"
}

if (-not $OnlyMigration -and "180_modo_comparacao_julgamento.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass('ahp.comparacao_colaborativa_ambiente') AND tgname='julgamento_modo_comparacao_imutavel' AND tgenabled='O');")) {
    $migrations += "180_modo_comparacao_julgamento.sql"
}

if (-not $OnlyMigration -and "181_matriz_integral_julgamento.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='ahp' AND table_name='comparacao_colaborativa_ambiente' AND column_name='matriz_integral');")) {
    $migrations += "181_matriz_integral_julgamento.sql"
}

if (-not $OnlyMigration -and "182_julgamento_dimensoes.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass('ahp.comparacao_colaborativa_ambiente') AND conname='comparacao_colaborativa_ambiente_modo_comparacao_check' AND pg_get_constraintdef(oid) LIKE '%duas_etapas%');")) {
    $migrations += "182_julgamento_dimensoes.sql"
}

if (-not $OnlyMigration -and "183_inscricoes_publicas_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_inscricao') IS NOT NULL;")) {
    $migrations += "183_inscricoes_publicas_ahp.sql"
}

if (-not $OnlyMigration -and "184_fila_publica_ahp.sql" -notin $migrations -and
    -not (Test-SltSql "SELECT to_regclass('ahp.comparacao_colaborativa_fila') IS NOT NULL")) {
    $migrations += "184_fila_publica_ahp.sql"
}

if (-not $OnlyMigration -and "185_exclusao_inscricoes_publicas_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('slt_user', 'sigma_user') AND NOT coalesce(has_table_privilege(oid, to_regclass('ahp.comparacao_colaborativa_inscricao'), 'DELETE'), false));")) {
    $migrations += "185_exclusao_inscricoes_publicas_ahp.sql"
}

if (-not $OnlyMigration -and "186_divulgacao_link_publico_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_divulgacao') IS NOT NULL AND to_regclass('ahp.comparacao_colaborativa_divulgacao_mensagem') IS NOT NULL;")) {
    $migrations += "186_divulgacao_link_publico_ahp.sql"
}

if (-not $OnlyMigration -and "187_exclusao_destinatarios_divulgacao_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_divulgacao') IS NOT NULL AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('slt_user', 'sigma_user') AND NOT coalesce(has_table_privilege(oid, to_regclass('ahp.comparacao_colaborativa_divulgacao'), 'DELETE'), false));")) {
    $migrations += "187_exclusao_destinatarios_divulgacao_ahp.sql"
}

if (-not $OnlyMigration -and "188_lembretes_automaticos_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_lembrete_config') IS NOT NULL AND to_regclass('ahp.comparacao_colaborativa_lembrete_envio') IS NOT NULL;")) {
    $migrations += "188_lembretes_automaticos_ahp.sql"
}

if (-not $OnlyMigration -and "189_listas_reutilizaveis_divulgacao_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_divulgacao_lista') IS NOT NULL;")) {
    $migrations += "189_listas_reutilizaveis_divulgacao_ahp.sql"
}

if (-not $OnlyMigration -and "190_notificacoes_lembretes_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT count(*) = 2 FROM information_schema.columns WHERE table_schema = 'ahp' AND table_name = 'comparacao_colaborativa_ambiente' AND column_name IN ('lembrete_notificacoes_ativas', 'lembrete_notificacoes_alteradas_em');")) {
    $migrations += "190_notificacoes_lembretes_ahp.sql"
}

if (-not $OnlyMigration -and "191_instituicao_destinatarios_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'ahp' AND table_name = 'comparacao_colaborativa_divulgacao' AND column_name = 'instituicao');")) {
    $migrations += "191_instituicao_destinatarios_ahp.sql"
}

if (-not $OnlyMigration -and "192_rascunhos_email_ahp.sql" -notin $migrations -and
    -not (Test-SchemaReady "SELECT to_regclass('ahp.comparacao_colaborativa_email_rascunho') IS NOT NULL;")) {
    $migrations += "192_rascunhos_email_ahp.sql"
}

if (-not $OnlyMigration -and "166_politica_usuarios_sicard.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT to_regclass('usuarios.perfil') IS NOT NULL AND to_regclass('usuarios.permissao') IS NOT NULL AND to_regclass('usuarios.perfil_permissao') IS NOT NULL AND to_regclass('usuarios.usuario_perfil') IS NOT NULL;")) {
        $migrations += "166_politica_usuarios_sicard.sql"
    }
}

if (-not $OnlyMigration -and "167_referenciar_perfis_sigma.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='usuarios' AND table_name='perfil' AND column_name='codigo' AND data_type='uuid') AND EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='usuarios' AND table_name='usuario_perfil' AND column_name='sigma_sincronizado_em');")) {
        $migrations += "167_referenciar_perfis_sigma.sql"
    }
}

if (-not $OnlyMigration -and "168_nomes_usuario_perfil.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT count(*)=3 FROM information_schema.columns WHERE table_schema='usuarios' AND table_name='usuario_perfil' AND column_name IN ('sigma_user_name','sigma_nome_completo','perfil_nome');")) {
        $migrations += "168_nomes_usuario_perfil.sql"
    }
}

if (-not $OnlyMigration -and "169_permissoes_operacao_sicard.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT to_regclass('usuarios.permissao') IS NOT NULL AND EXISTS (SELECT 1 FROM usuarios.permissao WHERE codigo='mocad.excluir') AND EXISTS (SELECT 1 FROM usuarios.permissao WHERE codigo='ferramentas.operar');")) {
        $migrations += "169_permissoes_operacao_sicard.sql"
    }
}

if (-not $OnlyMigration -and "153_central_pendencias.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT count(*)=6 FROM information_schema.columns WHERE table_schema='demandas' AND table_name='solicitacao_complementacao_demanda' AND column_name IN ('parecer_tecnico','mensagem_gestor','revisao','atualizado_por','atualizado_em','historico_edicoes');")) {
        $migrations += "153_central_pendencias.sql"
    }
}

if (-not $OnlyMigration -and "152_julgamentos_apenas_fase3.sql" -notin $migrations) {
    if (-not (Test-SchemaReady "SELECT to_regprocedure('ahp.criterios_fase3_matriz(jsonb)') IS NOT NULL;")) {
        $migrations += "152_julgamentos_apenas_fase3.sql"
    }
}

if (-not $OnlyMigration -and "136_corrigir_contrato_exportacao_seed.sql" -notin $migrations) {
    $seedQuery = @'
SELECT EXISTS (
    SELECT 1 FROM geoprocessamento.modelo_geoprocessamento
    WHERE id='funcao_fase2_normalizar_exportar' AND tipo='funcao'
      AND definicao #>> '{passos,1,algoritmo_id}'='OP-26'
      AND definicao #> '{passos,1,parametros}'=
          '{"raster_id":"$raster_id","nome_arquivo":"favorabilidade_normalizada.tif","formato_saida":"GeoTIFF"}'::jsonb
);
'@
    if (Test-SchemaReady $seedQuery) {
        $migrations += "136_corrigir_contrato_exportacao_seed.sql"
        Write-Ok "Contrato de exportacao do seed pendente; aplicando migration 136"
    }
}

function Invoke-PsycopgFile {
    param([string]$FilePath)
    if ((Split-Path -Leaf $FilePath) -eq "167_referenciar_perfis_sigma.sql") {
        Invoke-SigmaPolicyMigration
        return
    }
    $env:SLT_MIGRATION_FILE = $FilePath
    $python = Join-Path $Root ".venv\Scripts\python.exe"
    & $python -c 'import os, pathlib, psycopg; sql=pathlib.Path(os.environ[''SLT_MIGRATION_FILE'']).read_text(encoding=''utf-8-sig''); c=psycopg.connect(os.environ[''SLT_DATABASE_URL'']); c.execute(sql); c.commit(); c.close()'
    Remove-Item Env:SLT_MIGRATION_FILE -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { throw "psycopg falhou ($FilePath)" }
}

foreach ($name in $migrations) {
    $path = Join-Path $DbDir $name
    if (-not (Test-Path $path)) {
        Write-Err "Arquivo SQL nao encontrado: database/$name"
        exit 1
    }
}

try {
    if ($env:SLT_DATABASE_URL) {
        Write-Step "PostgreSQL remoto - aplicando migrations via psycopg"
        foreach ($name in $migrations) {
            $path = Join-Path $DbDir $name
            Invoke-PsycopgFile -FilePath $path
            Write-Ok $name
        }
    } elseif (Test-ContainerRunning $Container) {
        Write-Step "Container $Container - aplicando migrations via docker exec"
        foreach ($name in $migrations) {
            $path = Join-Path $DbDir $name
            Invoke-DockerPsqlFile -ContainerName $Container -Database $DbName -FilePath $path -User $DbUser
            Write-Ok $name
        }
    } elseif (Get-Command psql -ErrorAction SilentlyContinue) {
        Write-Step "psql local em ${HostAddr}:$Port"
        foreach ($name in $migrations) {
            $path = Join-Path $DbDir $name
            Invoke-PsqlFile -Database $DbName -FilePath $path
            Write-Ok $name
        }
    } else {
        Write-Err "Container $Container nao esta rodando."
        Write-Host "     Execute primeiro: .\scripts\start-db.ps1" -ForegroundColor Yellow
        exit 1
    }

    if (-not $OnlyMigration) {
        $GeoLoader = Join-Path $Root "scripts\load_geo_catalog.py"
        $VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
        $PythonExe = if (Test-Path $VenvPython) { $VenvPython } else { "python" }
        Write-Step "Carregando catalogo territorial em geo.unidade_espacial"
        & $PythonExe $GeoLoader
        if ($LASTEXITCODE -ne 0) { throw "Falha ao carregar catalogo geografico" }
        Write-Ok "Catalogo territorial e vinculos espaciais atualizados"
    }

    Write-Host ""
    Write-Host "========================================" -ForegroundColor White
    Write-Host "  Schema SLT aplicado com sucesso" -ForegroundColor Green
    if ($env:SLT_USE_SIGMA_POSTGRES -eq "true") {
        Write-Host "  Banco remoto: $($env:SIGMA_POSTGRES_HOST):$($env:SIGMA_POSTGRES_PORT)/slt_db" -ForegroundColor DarkGray
    } elseif ($env:SLT_DATABASE_URL) {
        Write-Host "  Banco remoto configurado em SLT_DATABASE_URL" -ForegroundColor DarkGray
    } else {
        Write-Host "  SLT_DATABASE_URL=postgresql://${DbUser}:***@${HostAddr}:${Port}/${DbName}" -ForegroundColor DarkGray
    }
    Write-Host "========================================" -ForegroundColor White
    Write-Host ""
} catch {
    Write-Err $_.Exception.Message
    exit 1
}
