[CmdletBinding()]
param(
    [string]$ConfigDirectory
)

# Register a user-level PyCharm External Tool.  It starts only the `li` terminal
# command in the current project; model selection and loading remain explicit.
if (-not $ConfigDirectory) {
    $root = Join-Path $env:APPDATA 'JetBrains'
    $ConfigDirectory = Get-ChildItem -LiteralPath $root -Directory -Filter 'PyCharm*' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $ConfigDirectory -or -not (Test-Path -LiteralPath $ConfigDirectory -PathType Container)) {
    throw 'No PyCharm user configuration directory was found.'
}

$toolsDirectory = Join-Path $ConfigDirectory 'options\tools'
$destination = Join-Path $toolsDirectory 'External Tools.xml'
New-Item -ItemType Directory -Path $toolsDirectory -Force | Out-Null
if (Test-Path -LiteralPath $destination) {
    $backup = "$destination.$((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')).bak"
    Copy-Item -LiteralPath $destination -Destination $backup -ErrorAction Stop
}

$xml = New-Object System.Xml.XmlDocument
if (Test-Path -LiteralPath $destination) {
    $xml.Load($destination)
} else {
    $xml.LoadXml('<toolSet name="External Tools"/>')
}
$toolSet = $xml.SelectSingleNode('/toolSet')
if ($null -eq $toolSet) {
    # Version 1 of this installer used the general application-settings wrapper.
    # That wrapper is silently ignored for this special per-tool file, so migrate
    # any entries it contains before registering the corrected native schema.
    $legacyTools = @($xml.SelectNodes('/application/component[@name="ExternalTools"]/tool'))
    if ($legacyTools.Count -eq 0) {
        throw 'Invalid PyCharm External Tools XML: expected /toolSet[@name="External Tools"].'
    }
    $replacement = New-Object System.Xml.XmlDocument
    $replacement.LoadXml('<toolSet name="External Tools"/>')
    foreach ($legacyTool in $legacyTools) {
        [void]$replacement.DocumentElement.AppendChild($replacement.ImportNode($legacyTool, $true))
    }
    $xml = $replacement
    $toolSet = $xml.DocumentElement
}
if ($toolSet.GetAttribute('name') -ne 'External Tools') {
    throw 'Invalid PyCharm External Tools XML: expected /toolSet[@name="External Tools"].'
}
$old = $toolSet.SelectSingleNode("tool[@name='Local Inference']")
if ($null -ne $old) { [void]$toolSet.RemoveChild($old) }

$tool = $xml.CreateElement('tool')
$tool.SetAttribute('name', 'Local Inference')
$tool.SetAttribute('description', 'Open the persistent local-inference terminal UI for this project.')
$tool.SetAttribute('showInMainMenu', 'true')
$tool.SetAttribute('showInEditor', 'false')
$tool.SetAttribute('showInProject', 'true')
$tool.SetAttribute('showInSearchPopup', 'true')
$tool.SetAttribute('disabled', 'false')
$tool.SetAttribute('useConsole', 'true')
$tool.SetAttribute('showConsoleOnStdOut', 'true')
$tool.SetAttribute('showConsoleOnStdErr', 'true')
$tool.SetAttribute('synchronizeAfterRun', 'false')
$exec = $xml.CreateElement('exec')
foreach ($pair in @(
    @{ name = 'COMMAND'; value = 'C:\Users\user\.local\bin\li.cmd' },
    @{ name = 'PARAMETERS'; value = 'shell --cold --root $ProjectFileDir$' },
    @{ name = 'WORKING_DIRECTORY'; value = '$ProjectFileDir$' }
)) {
    $option = $xml.CreateElement('option')
    $option.SetAttribute('name', $pair.name)
    $option.SetAttribute('value', $pair.value)
    [void]$exec.AppendChild($option)
}
[void]$tool.AppendChild($exec)
[void]$toolSet.AppendChild($tool)
$xml.Save($destination)
Write-Host "Installed PyCharm External Tool 'Local Inference': $destination"
Write-Host 'Restart PyCharm once, then use Tools > External Tools > Local Inference.'
