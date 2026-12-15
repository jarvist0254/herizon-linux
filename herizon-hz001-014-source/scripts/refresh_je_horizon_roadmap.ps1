[CmdletBinding()]
param(
    [switch]$VerifyOnly
)

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$roadmapRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot '.JE_horizon-roadmap'))
$qovaryxRolexRoot = 'E:\vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE'
$legacyRolexRoot = 'E:\ROLEX_COMPREHENSIVE'
$activeRolexRoot = if (Test-Path -LiteralPath $qovaryxRolexRoot) { $qovaryxRolexRoot } else { $legacyRolexRoot }

$entries = [Collections.Generic.List[object]]::new()

function Add-RoadmapDocument {
    param(
        [Parameter(Mandatory)][string]$Project,
        [Parameter(Mandatory)][string]$SourceRoot,
        [Parameter(Mandatory)][string]$RelativePath,
        [Parameter(Mandatory)][string]$Authority,
        [Parameter(Mandatory)][string]$Relationship
    )

    $source = [IO.Path]::GetFullPath((Join-Path $SourceRoot $RelativePath))
    $destination = [IO.Path]::GetFullPath((Join-Path (Join-Path $roadmapRoot $Project) $RelativePath))
    $prefix = $roadmapRoot.TrimEnd('\') + '\'
    if (-not $destination.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Roadmap destination escaped the control tree: $destination"
    }
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "Allowlisted roadmap source is missing: $source"
    }
    $entries.Add([pscustomobject]@{
        Project = $Project
        SourcePath = $source
        RoadmapPath = $destination
        Authority = $Authority
        Relationship = $Relationship
    })
}

$umbrellaDocs = @(
    'PYCHARM_SETUP.md',
    'docs\PROJECT_INDEX.md',
    'docs\HERIZON_PRESENCE_STATUS.md',
    'docs\JARVIS_MVP_OPERATOR_GUIDE.md',
    'docs\BOUNDARY_RUNNER_PATCH_PLAN.md',
    'docs\herizon-linux\PLAN.md',
    'docs\portfolio\README.md',
    'docs\portfolio\JARVIS.md',
    'docs\portfolio\MASTER_PROJECT_ROADMAP_20260907.md',
    'docs\portfolio\VISION_AND_ROADMAP.md',
    'docs\portfolio\ARCHITECTURE.md',
    'docs\portfolio\WINDOWS_SPEC.md',
    'docs\portfolio\LINUX_SPEC.md',
    'docs\portfolio\BUSINESS_EMAIL_MARKETING_SPEC.md',
    'docs\portfolio\COMPLIANCE_AUTOMATION_ROADMAP.md',
    'docs\portfolio\ACCEPTANCE_AND_DECISIONS.md',
    'docs\portfolio\TASKS_AND_CHECKLISTS.md',
    'docs\portfolio\NEXT_SESSION.md',
    'docs\portfolio\HANDOFF_20260907_CATALOG_MODELS.md'
)
foreach ($path in $umbrellaDocs) {
    Add-RoadmapDocument -Project 'je-horizon' -SourceRoot $projectRoot -RelativePath $path `
        -Authority 'JE_HORIZON_CURRENT' -Relationship 'umbrella roadmap and acceptance control'
}

$liDocs = @(
    'README.md',
    'FINDINGS.md',
    'PLAN.md',
    'SPEC.md',
    'MODEL_DOSSIER.md',
    'LOOP_STATE.md',
    'HARNESS_FREEZE.md',
    'LOCAL_INTELLIGENCE.md',
    'INTERFACES.md',
    'docs\superpowers\specs\2026-08-31-current-model-tournament-design.md',
    'docs\superpowers\specs\2026-09-01-research-inclusive-model-tournament-design.md',
    'docs\superpowers\specs\2026-09-02-local-inference-control-surface-design.md',
    'docs\superpowers\specs\2026-09-03-curated-winner-catalog-design.md',
    'docs\superpowers\specs\2026-09-03-local-intelligence-native-clients-design.md',
    'docs\superpowers\specs\2026-09-03-persistent-conversations-and-federated-retrieval-design.md',
    'docs\superpowers\specs\2026-09-04-local-intelligence-completion-design.md',
    'docs\superpowers\specs\2026-09-04-local-intelligence-shared-engine-design.md'
)
foreach ($path in $liDocs) {
    Add-RoadmapDocument -Project 'local-intelligence' -SourceRoot $projectRoot -RelativePath $path `
        -Authority 'LI_IMPLEMENTATION_CURRENT' -Relationship 'document copy; model-tournament evidence remains in LI results'
}

$qovaryxDocs = @(
    'docs\SETTINGS_OPTIMIZATION_PLAN.md',
    'V34_DATASET_DESIGN.md',
    'v32_dataset\V32_DATASET_SPEC.md',
    'evals\vfai_dev_docs\v6_dataset\DATASET_SPEC.md',
    'evals\vfai_dev_docs\audits\ng09_options_iv_adapter_design.md',
    'evals\vfai_dev_docs\audits\own_base_trade_data_plan_20260519.md',
    'evals\vfai_dev_docs\audits\perfect_trader_corpus_plan_20260519.md',
    'evals\vfai_dev_docs\audits\compact_capacity_research_and_test_plan_20260519.md',
    'evals\vfai_dev_docs\audits\one_b_attemptability_architecture_20260519.md',
    'evals\vfai_dev_docs\audits\android_local_model_plan_20260519.md',
    'SESSION_HANDOFF_20260512.md',
    'SESSION_HANDOFF_20260514.md',
    'SESSION_HANDOFF_20260515.md',
    'SESSION_HANDOFF_20260516.md',
    'SESSION_HANDOFF_V37_20260517.md'
)
foreach ($path in $qovaryxDocs) {
    Add-RoadmapDocument -Project 'qovaryx' -SourceRoot 'E:\vfai-x_3.5_9b' -RelativePath $path `
        -Authority 'QOVARYX_PRODUCT' -Relationship 'product roadmap, specification, or historical handoff'
}

$rolexDocs = @('README.md', 'VERSION.md')
$rolexDocs += Get-ChildItem -LiteralPath (Join-Path $activeRolexRoot '01_spec') -File -Filter '*.md' | ForEach-Object { '01_spec\' + $_.Name }
$rolexDocs += Get-ChildItem -LiteralPath (Join-Path $activeRolexRoot '08_data_plan') -File -Filter '*.md' | ForEach-Object { '08_data_plan\' + $_.Name }
$rolexDocs += Get-ChildItem -LiteralPath (Join-Path $activeRolexRoot '09_factory_plan') -File -Filter '*.md' | ForEach-Object { '09_factory_plan\' + $_.Name }
$rolexDocs += Get-ChildItem -LiteralPath (Join-Path $activeRolexRoot '09_factory_plan\spec_sheets') -File -Filter '*.md' | ForEach-Object { '09_factory_plan\spec_sheets\' + $_.Name }
foreach ($path in ($rolexDocs | Sort-Object -Unique)) {
    Add-RoadmapDocument -Project 'qovaryx\rolex' -SourceRoot $activeRolexRoot -RelativePath $path `
        -Authority 'ROLEX_CURRENT_IN_QOVARYX' -Relationship 'trading and Rolex plan/spec; generated evidence and outputs excluded'
}

$contractorDocs = @(
    'README.md',
    'AUTONOMOUS_LAUNCH_PLAN_20260605.md',
    'GO_LIVE_STATUS_20260605.md',
    'DEPLOY_CHECKLIST.md',
    'contractor-command-center\ARCHITECTURE.md',
    'contractor-command-center\README.md'
)
foreach ($path in $contractorDocs) {
    Add-RoadmapDocument -Project 'contractor-platform' -SourceRoot 'E:\Lead_rescue' -RelativePath $path `
        -Authority 'CONTRACTOR_PRODUCT' -Relationship 'product roadmap, status, architecture, or checklist'
}

$wfiDocs = @(
    'WINDOWS_FILE_INTELLIGENCE_PRODUCT_DOSSIER_20260814.md',
    'WINDOWS_FILE_INTELLIGENCE_PRODUCT_DOSSIER_20260814.pdf',
    'source_docs\ALBUMPILOT_FULL_PRODUCT_SPEC_20260814.md',
    'source_docs\DRIVE_MANIFEST_APP_PRODUCT_CONCEPT_20260814.md',
    'source_docs\DRIVE_MANIFEST_INDEX.md',
    'source_docs\TODO_ARCHIVE-JOB-CONTROLLER_SPEC_R5.md'
)
foreach ($path in $wfiDocs) {
    Add-RoadmapDocument -Project 'windows-file-intelligence' -SourceRoot 'E:\WindowsFileIntelligence' -RelativePath $path `
        -Authority 'WINDOWS_FILE_INTELLIGENCE_PRODUCT' -Relationship 'product dossier or source specification'
}

Add-RoadmapDocument -Project 'jehorizon-web' -SourceRoot 'E:\jehorizon-llc' -RelativePath 'hf-org-README.md' `
    -Authority 'WEBSITE_OVERVIEW_ONLY' -Relationship 'maintained overview; standalone roadmap/spec is NOT_PRESENT'

$pythonGpuDocs = @(
    'README.md',
    'ARCHITECTURE.md',
    'MIGRATION_PLAN_20260724.md',
    'BOX_WIDE_DUAL_USE_SPEC_DRAFT_20260729.md',
    'docs\GPU_ACCELERATION_EXECUTION_STATUS_20260724.md',
    'dualcompute\README.md',
    'crunch_toolbox_v1\EXTENSION_SPECS.md',
    'dual_use_prework_20260729\prerouter_mvp\MVP_ACCEPTANCE_CHECKLIST.md',
    'dual_use_prework_20260729\RESUME_DRYRUN_CHECKLIST.md'
)
foreach ($path in $pythonGpuDocs) {
    Add-RoadmapDocument -Project 'python-gpu' -SourceRoot 'E:\python_gpu' -RelativePath $path `
        -Authority 'PYTHON_GPU_PLATFORM' -Relationship 'CPU/GPU execution architecture, specification, or measured status'
}

$pyreDocs = @(
    'README.md',
    'ROADMAP.md',
    'SECURITY.md',
    'CHANGELOG.md',
    'docs\adaptive-routing-and-materialization.md',
    'docs\architecture.md',
    'docs\canonical-sync.md',
    'docs\durability-and-io.md',
    'docs\hardware-allocation.md',
    'docs\optimization-recipes.md',
    'docs\provenance.md',
    'docs\publication-checklist.md',
    'docs\resource-telemetry-and-burst-smoothing.md',
    'docs\task-resume.md',
    'docs\validated-finalization.md',
    'docs\warm-state-service.md'
)
foreach ($path in $pyreDocs) {
    Add-RoadmapDocument -Project 'pyre' -SourceRoot 'E:\python-gpu-maximize' -RelativePath $path `
        -Authority 'PYRE_PRODUCT_CURRENT' -Relationship 'installable CPU/GPU execution harness roadmap, architecture, security, or operating specification'
}

Add-RoadmapDocument -Project 'shared-specs' -SourceRoot 'E:\docs' -RelativePath 'DRIVE_MANIFEST_INDEX.md' `
    -Authority 'DRIVE_MANIFEST_OPERATOR_CONTRACT' -Relationship 'shared discovery and refresh specification'

if (-not $VerifyOnly) {
    New-Item -ItemType Directory -Path $roadmapRoot -Force | Out-Null
}

$manifestRows = [Collections.Generic.List[object]]::new()
foreach ($entry in $entries) {
    if (-not $VerifyOnly) {
        $destinationDirectory = Split-Path -Parent $entry.RoadmapPath
        New-Item -ItemType Directory -Path $destinationDirectory -Force | Out-Null
        $temporary = $entry.RoadmapPath + '.tmp.' + $PID
        Copy-Item -LiteralPath $entry.SourcePath -Destination $temporary -Force
        Move-Item -LiteralPath $temporary -Destination $entry.RoadmapPath -Force
    }

    if (-not (Test-Path -LiteralPath $entry.RoadmapPath -PathType Leaf)) {
        throw "Roadmap copy is missing: $($entry.RoadmapPath)"
    }
    $sourceHash = (Get-FileHash -LiteralPath $entry.SourcePath -Algorithm SHA256).Hash
    $destinationHash = (Get-FileHash -LiteralPath $entry.RoadmapPath -Algorithm SHA256).Hash
    if ($sourceHash -ne $destinationHash) {
        throw "Roadmap hash mismatch: $($entry.SourcePath) -> $($entry.RoadmapPath)"
    }
    $manifestRows.Add([pscustomobject]@{
        Project = $entry.Project
        SourcePath = $entry.SourcePath
        RoadmapPath = $entry.RoadmapPath
        Sha256 = $sourceHash
        Authority = $entry.Authority
        Relationship = $entry.Relationship
        SourceModified = (Get-Item -LiteralPath $entry.SourcePath).LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss zzz')
    })
}

$duplicates = $manifestRows | Group-Object RoadmapPath | Where-Object Count -gt 1
if ($duplicates) {
    throw "Duplicate roadmap destinations: $($duplicates.Name -join ', ')"
}

$manifestPath = Join-Path $roadmapRoot 'DOCUMENT_MANIFEST.csv'
if (-not $VerifyOnly) {
    $manifestRows | Sort-Object Project, RoadmapPath | Export-Csv -LiteralPath $manifestPath -NoTypeInformation -Encoding utf8
}
elseif (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "Roadmap manifest is missing: $manifestPath"
}

Write-Output ("JE Horizon roadmap verified: {0} documents across {1} project groups" -f $manifestRows.Count, (($manifestRows.Project | Sort-Object -Unique).Count))
Write-Output ("Rolex document authority root: {0}" -f $activeRolexRoot)
Write-Output ("Manifest: {0}" -f $manifestPath)
