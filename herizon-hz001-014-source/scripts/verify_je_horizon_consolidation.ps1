[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$errors = [Collections.Generic.List[string]]::new()

function Add-CheckError([string]$Message) {
    $script:errors.Add($Message)
}

& (Join-Path $PSScriptRoot 'refresh_je_horizon_roadmap.ps1') -VerifyOnly

$roadmapRoot = Join-Path $projectRoot '.JE_horizon-roadmap'
$documentManifest = Import-Csv -LiteralPath (Join-Path $roadmapRoot 'DOCUMENT_MANIFEST.csv')
if ($documentManifest.Count -ne 142) {
    Add-CheckError "expected 142 roadmap documents, found $($documentManifest.Count)"
}
$expectedGroups = @(
    'contractor-platform', 'je-horizon', 'jehorizon-web', 'local-intelligence',
    'pyre', 'python-gpu', 'qovaryx', 'qovaryx\rolex', 'shared-specs',
    'windows-file-intelligence'
)
$actualGroups = @($documentManifest.Project | Sort-Object -Unique)
if (Compare-Object $expectedGroups $actualGroups) {
    Add-CheckError 'roadmap project groups differ from the approved ten-group inventory'
}

$complianceFiles = @(
    (Join-Path $projectRoot 'docs\portfolio\COMPLIANCE_AUTOMATION_ROADMAP.md'),
    (Join-Path $roadmapRoot 'compliance\README.md'),
    (Join-Path $roadmapRoot 'compliance\PROJECT_SCOPE.csv'),
    (Join-Path $roadmapRoot 'compliance\CONTROL_REGISTER.csv'),
    (Join-Path $roadmapRoot 'compliance\EVIDENCE_INDEX.csv')
)
foreach ($complianceFile in $complianceFiles) {
    if (-not (Test-Path -LiteralPath $complianceFile -PathType Leaf) -or (Get-Item -LiteralPath $complianceFile).Length -eq 0) {
        Add-CheckError "missing or empty compliance-readiness file: $complianceFile"
    }
}
$complianceRoadmap = Get-Content -LiteralPath $complianceFiles[0] -Raw
foreach ($requiredTerm in @('ISO/IEC 27001:2022', 'SOC 1', 'HIPAA', 'GDPR', 'does not make JE Horizon certified, attested, or legally compliant')) {
    if (-not $complianceRoadmap.Contains($requiredTerm)) {
        Add-CheckError "compliance roadmap lacks required boundary: $requiredTerm"
    }
}
$projectScope = Import-Csv -LiteralPath (Join-Path $roadmapRoot 'compliance\PROJECT_SCOPE.csv')
if ($projectScope.Count -ne 8) {
    Add-CheckError "expected eight compliance project-scope rows, found $($projectScope.Count)"
}
$controlRegister = Import-Csv -LiteralPath (Join-Path $roadmapRoot 'compliance\CONTROL_REGISTER.csv')
if ($controlRegister.Count -lt 10 -or 'SOC-01' -notin $controlRegister.ControlId) {
    Add-CheckError 'compliance control register is incomplete or lacks SOC-01'
}
if (@($projectScope.Status + $controlRegister.Status | Where-Object { $_ -notin @('NOT_CHECKED', 'PARTIAL') }).Count -gt 0) {
    Add-CheckError 'compliance registers contain an unsupported success status'
}

$forbiddenRoadmapFiles = Get-ChildItem -LiteralPath $roadmapRoot -Recurse -File | Where-Object {
    $_.Extension -match '(?i)^\.(db|sqlite|sqlite3|pem|key|pfx|p12|onnx|gguf|safetensors|log)$' -or
    $_.FullName -match '(?i)[\\/](models?|credentials?|secrets?|results?|outputs?|logs?|runtime|state|evidence)[\\/]'
}
if ($forbiddenRoadmapFiles.Count -gt 0) {
    Add-CheckError "forbidden runtime/secret artifact entered roadmap tree: $($forbiddenRoadmapFiles.FullName -join ', ')"
}
$secretPattern = '(?i)(AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{20,})'
$secretCandidateFiles = [Collections.Generic.List[string]]::new()
foreach ($textFile in Get-ChildItem -LiteralPath $roadmapRoot -Recurse -File | Where-Object Extension -in @('.md', '.txt', '.csv', '.json', '.yaml', '.yml', '.ps1', '.py')) {
    if ([regex]::IsMatch((Get-Content -LiteralPath $textFile.FullName -Raw), $secretPattern)) {
        $secretCandidateFiles.Add($textFile.FullName)
    }
}
if ($secretCandidateFiles.Count -gt 0) {
    Add-CheckError "possible embedded secret material in roadmap file(s): $($secretCandidateFiles -join ', ')"
}

$moduleXml = [xml](Get-Content -LiteralPath (Join-Path $projectRoot '.idea\modules.xml') -Raw)
$moduleNodes = @($moduleXml.project.component.modules.module)
$expectedModules = @(
    'contractor-platform', 'je-horizon-umbrella', 'jehorizon-web',
    'local-intelligence', 'pyre-gpu', 'python-gpu-platform', 'qovaryx',
    'windows-file-intelligence'
)
$actualModules = [Collections.Generic.List[string]]::new()
$moduleRoots = [Collections.Generic.List[object]]::new()
foreach ($moduleNode in $moduleNodes) {
    $imlPath = $moduleNode.filepath.Replace('$PROJECT_DIR$', $projectRoot).Replace('/', '\')
    if (-not (Test-Path -LiteralPath $imlPath -PathType Leaf)) {
        Add-CheckError "missing PyCharm module file: $imlPath"
        continue
    }
    $moduleName = [IO.Path]::GetFileNameWithoutExtension($imlPath)
    $actualModules.Add($moduleName)
    $imlXml = [xml](Get-Content -LiteralPath $imlPath -Raw)
    $manager = @($imlXml.module.component) | Where-Object { $_.name -eq 'NewModuleRootManager' }
    foreach ($content in @($manager.content)) {
        $raw = ([string]$content.url).Replace('file://$MODULE_DIR$', $projectRoot.Replace('\', '/')).Replace('file://', '').Replace('/', '\')
        $resolved = [IO.Path]::GetFullPath($raw)
        if (-not (Test-Path -LiteralPath $resolved -PathType Container)) {
            Add-CheckError "missing PyCharm content root: $resolved"
        }
        foreach ($exclude in @($content.excludeFolder)) {
            if ($null -eq $exclude) { continue }
            $excludeRaw = ([string]$exclude.url).Replace('file://$MODULE_DIR$', $projectRoot.Replace('\', '/')).Replace('file://', '').Replace('/', '\')
            $excludeResolved = [IO.Path]::GetFullPath($excludeRaw)
            if ($excludeResolved -eq $resolved) {
                Add-CheckError "module content root excludes itself: $moduleName -> $resolved"
            }
        }
        $moduleRoots.Add([pscustomobject]@{ Module = $moduleName; Root = $resolved })
    }
}
if (Compare-Object $expectedModules @($actualModules | Sort-Object -Unique)) {
    Add-CheckError 'PyCharm module list differs from the approved eight modules'
}
$expectedPythonGpuRoots = @(
    'E:\python_gpu\benchmarks',
    'E:\python_gpu\box_optimization',
    'E:\python_gpu\crunch_toolbox_v1',
    'E:\python_gpu\docs',
    'E:\python_gpu\dualcompute',
    'E:\python_gpu\portable_core',
    'E:\python_gpu\tools\auto_accel'
) | ForEach-Object { [IO.Path]::GetFullPath($_) }
$actualPythonGpuRoots = @($moduleRoots | Where-Object Module -eq 'python-gpu-platform' | Select-Object -ExpandProperty Root | Sort-Object -Unique)
if (Compare-Object $expectedPythonGpuRoots $actualPythonGpuRoots) {
    Add-CheckError 'Python GPU module roots differ from the approved disjoint set'
}
$pythonGpuFiles = Get-ChildItem -LiteralPath $actualPythonGpuRoots -Recurse -File -Filter '*.py' -ErrorAction SilentlyContinue
if ($pythonGpuFiles.Count -lt 1) {
    Add-CheckError 'Python GPU module exposes no Python files'
}
$actualPyreRoots = @($moduleRoots | Where-Object Module -eq 'pyre-gpu' | Select-Object -ExpandProperty Root | Sort-Object -Unique)
$expectedPyreRoot = [IO.Path]::GetFullPath('E:\python-gpu-maximize')
if ($actualPyreRoots.Count -ne 1 -or $actualPyreRoots[0] -ne $expectedPyreRoot) {
    Add-CheckError 'PyRe pyre-gpu module does not resolve only to E:\python-gpu-maximize'
}
$pyrePythonFiles = @(Get-ChildItem -LiteralPath (Join-Path $expectedPyreRoot 'src') -Recurse -File -Filter '*.py' -ErrorAction SilentlyContinue)
if ($pyrePythonFiles.Count -lt 1) {
    Add-CheckError 'PyRe project exposes no installable Python source files'
}

$rolexRoot = 'E:\vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE'
$rolexLedger = Import-Csv -LiteralPath (Join-Path $rolexRoot 'MIGRATION_LEDGER_20260907.csv')
if ($rolexLedger.Count -ne 52) {
    Add-CheckError "expected 52 migrated Rolex documents, found $($rolexLedger.Count)"
}
$pointerMarker = '<!-- ROLEX_DOCUMENT_AUTHORITY: MOVED_TO_QOVARYX; migration=2026-09-07 -->'
foreach ($row in $rolexLedger) {
    if (-not (Test-Path -LiteralPath $row.DestinationPath -PathType Leaf)) {
        Add-CheckError "missing migrated Rolex document: $($row.DestinationPath)"
        continue
    }
    if ((Get-FileHash -LiteralPath $row.DestinationPath -Algorithm SHA256).Hash -ne $row.DestinationSha256) {
        Add-CheckError "migrated Rolex hash mismatch: $($row.DestinationPath)"
    }
    if ((Get-Content -LiteralPath $row.SourcePath -TotalCount 1) -ne $pointerMarker) {
        Add-CheckError "missing Rolex compatibility pointer: $($row.SourcePath)"
    }
}
foreach ($excluded in @('02_ported_gates', '02_source_snapshot', '03_replay_engine', '04_inputs', '05_runs', '06_evidence', '07_archive')) {
    if (-not (Test-Path -LiteralPath (Join-Path 'E:\ROLEX_COMPREHENSIVE' $excluded) -PathType Container)) {
        Add-CheckError "standalone Rolex excluded tree moved or missing: $excluded"
    }
    if (Test-Path -LiteralPath (Join-Path $rolexRoot $excluded)) {
        Add-CheckError "excluded Rolex tree entered Qovaryx documents: $excluded"
    }
}

$portfolioSource = Join-Path $projectRoot 'docs\portfolio'
$mirrorRoots = @('C:\Users\user\Desktop\herizon', 'C:\Users\user\PycharmProjects\herizon')
$portfolioFiles = Get-ChildItem -LiteralPath $portfolioSource -File -Filter '*.md'
foreach ($mirrorRoot in $mirrorRoots) {
    foreach ($source in $portfolioFiles) {
        $destination = Join-Path $mirrorRoot $source.Name
        if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) {
            Add-CheckError "missing portfolio mirror: $destination"
            continue
        }
        if ((Get-FileHash -LiteralPath $source.FullName -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash) {
            Add-CheckError "portfolio mirror hash mismatch: $destination"
        }
    }
}
if ((Get-FileHash -LiteralPath (Join-Path $portfolioSource 'JARVIS.md') -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath 'C:\Users\user\Desktop\JARVIS.md' -Algorithm SHA256).Hash) {
    Add-CheckError 'Desktop JARVIS entrypoint hash mismatch'
}

$linkDocuments = @(
    (Join-Path $roadmapRoot 'MASTER_ROADMAP.md'),
    (Join-Path $projectRoot 'docs\PROJECT_INDEX.md'),
    (Join-Path $portfolioSource 'README.md'),
    (Join-Path $portfolioSource 'NEXT_SESSION.md'),
    (Join-Path $portfolioSource 'MASTER_PROJECT_ROADMAP_20260907.md'),
    (Join-Path $portfolioSource 'COMPLIANCE_AUTOMATION_ROADMAP.md')
)
$markdownLinkPattern = '\[[^\]]*\]\(([^)]+)\)'
foreach ($linkDocument in $linkDocuments) {
    $text = Get-Content -LiteralPath $linkDocument -Raw
    foreach ($match in [regex]::Matches($text, $markdownLinkPattern)) {
        $target = $match.Groups[1].Value.Trim().Trim('<', '>')
        if ($target -match '^(?i)(https?://|mailto:|#)' -or [IO.Path]::IsPathRooted($target)) {
            continue
        }
        $pathOnly = ($target -split '#', 2)[0]
        if (-not $pathOnly) { continue }
        $resolvedTarget = [IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $linkDocument) $pathOnly))
        if (-not (Test-Path -LiteralPath $resolvedTarget)) {
            Add-CheckError "broken relative Markdown link: $linkDocument -> $target"
        }
    }
}

$recycleRows = @(Import-Csv -LiteralPath (Join-Path $roadmapRoot 'RECYCLE_LEDGER_20260907.csv'))
if ($recycleRows.Count -lt 1) {
    Add-CheckError 'Recycle ledger is empty'
}
foreach ($recycleRow in $recycleRows) {
    if ($recycleRow.Status -eq 'PRESERVED_DISTINCT_PROJECT') {
        if (-not (Test-Path -LiteralPath $recycleRow.OriginalPath -PathType Leaf)) {
            Add-CheckError "preserved distinct project metadata is missing: $($recycleRow.OriginalPath)"
        }
        elseif ((Get-FileHash -LiteralPath $recycleRow.OriginalPath -Algorithm SHA256).Hash -ne $recycleRow.Sha256) {
            Add-CheckError "preserved distinct project metadata hash mismatch: $($recycleRow.OriginalPath)"
        }
        if ([int]$recycleRow.ConsumerCount -lt 1) {
            Add-CheckError "preserved distinct project has no recorded consumer: $($recycleRow.OriginalPath)"
        }
        continue
    }
    if ($recycleRow.Status -ne 'RECYCLED_TRANSIENT_DUPLICATE') {
        Add-CheckError "unsupported Recycle ledger status: $($recycleRow.Status)"
        continue
    }
    if (-not (Test-Path -LiteralPath $recycleRow.ReplacementPath -PathType Leaf)) {
        Add-CheckError "recycle replacement is missing: $($recycleRow.ReplacementPath)"
    }
    elseif ((Get-FileHash -LiteralPath $recycleRow.ReplacementPath -Algorithm SHA256).Hash -ne $recycleRow.ReplacementSha256) {
        Add-CheckError "recycle replacement hash mismatch: $($recycleRow.ReplacementPath)"
    }
    if ([int]$recycleRow.ConsumerCount -ne 0) {
        Add-CheckError "recycle ledger row has nonzero consumer count: $($recycleRow.OriginalPath)"
    }
}

$manifestFiles = @('E:\.MANIFEST.md', 'E:\.MANIFEST.paths.txt', 'E:\.MANIFEST.tree.txt')
foreach ($manifestFile in $manifestFiles) {
    if (-not (Test-Path -LiteralPath $manifestFile -PathType Leaf) -or (Get-Item -LiteralPath $manifestFile).Length -eq 0) {
        Add-CheckError "missing or empty E-drive manifest: $manifestFile"
    }
}
$manifestStatePath = 'E:\python_gpu\drive_manifest\state.json'
if (-not (Test-Path -LiteralPath $manifestStatePath -PathType Leaf)) {
    Add-CheckError "missing E-drive manifest health state: $manifestStatePath"
}
else {
    $manifestState = Get-Content -LiteralPath $manifestStatePath -Raw | ConvertFrom-Json
    if (-not $manifestState.drives.E.snapshot_present -or $manifestState.drives.E.indexed_entries -lt 1) {
        Add-CheckError 'E-drive manifest health state does not show a populated snapshot'
    }
}
if (Test-Path -LiteralPath 'E:\.MANIFEST.paths.txt' -PathType Leaf) {
    foreach ($needle in @(
        '.JE_horizon-roadmap\MASTER_ROADMAP.md',
        'vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE\README.md',
        'herizon-hz001-014-source\.idea\python-gpu-platform.iml',
        'herizon-hz001-014-source\.idea\pyre-gpu.iml',
        'python-gpu-maximize\ROADMAP.md'
    )) {
        & rg -q -F $needle 'E:\.MANIFEST.paths.txt'
        if ($LASTEXITCODE -ne 0) {
            Add-CheckError "E-drive path manifest lacks representative entry: $needle"
        }
    }
}

$protectedProcesses = Get-CimInstance Win32_Process | Where-Object {
    $_.ProcessId -ne $PID -and $_.CommandLine -and
    $_.CommandLine -match '(?i)(indicator_tournament|launch_supervised_rolex|universal_task_controller|factory_worker|rolex.*launcher)'
}
if ($protectedProcesses.Count -gt 0) {
    Add-CheckError "protected worker/tournament processes observed: $($protectedProcesses.ProcessId -join ',')"
}

$summary = [ordered]@{
    roadmap_documents = $documentManifest.Count
    roadmap_groups = $actualGroups.Count
    pycharm_modules = ($actualModules | Sort-Object -Unique).Count
    pycharm_content_roots = $moduleRoots.Count
    python_gpu_roots = $actualPythonGpuRoots.Count
    python_gpu_python_files = $pythonGpuFiles.Count
    pyre_roots = $actualPyreRoots.Count
    pyre_python_files = $pyrePythonFiles.Count
    rolex_documents = $rolexLedger.Count
    portfolio_mirror_files_per_copy = $portfolioFiles.Count
    compliance_scope_rows = $projectScope.Count
    compliance_controls = $controlRegister.Count
    possible_secret_files = $secretCandidateFiles.Count
    forbidden_roadmap_artifacts = $forbiddenRoadmapFiles.Count
    recycled_transient_files = @($recycleRows | Where-Object Status -eq 'RECYCLED_TRANSIENT_DUPLICATE').Count
    protected_process_matches = $protectedProcesses.Count
    errors = $errors.Count
}
$summary | ConvertTo-Json
if ($errors.Count -gt 0) {
    $errors | ForEach-Object { Write-Error $_ }
    exit 1
}
