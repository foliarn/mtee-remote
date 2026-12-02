<#
.SYNOPSIS
    Deploys the MTEE Remote server from this PC to the home server.

.DESCRIPTION
    The repository is private, so the server cannot download it. This script sends one commit as
    a local archive and updates the server from it. The steps, in order; the deploy stops at the
    first one that fails and names it:

      1. commit     the commit to deploy (-Ref, default HEAD). A dirty working tree is refused
                    unless -Ref is given explicitly.
      2. archive    git archive of the commit, in a temporary folder of this PC.
      3. incoming   the folder ~/.local/share/mtee-remote/incoming on the server.
      4. copy       the archive is copied there as mtee-remote-<shortsha>.tar.gz.
      5. backup     an online SQLite backup of the database, inside the container, in
                    /data/db-backups (skipped with -SkipBackup). Its integrity check must be ok.
      6. admin      mtee-remote-admin is reinstalled from the archive's server/admin
                    (skipped with -SkipAdmin).
      7. update     mtee-remote-admin --update-from <archive>: the source is replaced (the one
                    before is kept as source.previous), the image is rebuilt, the container is
                    restarted and /health is awaited.
      8. settings   ~/.config/mtee-remote/admin.json is set to the repository and the commit.
      9. health     /health is read once more, and a summary is printed.

    No password or token is used. ssh and scp use the keys of the user, as usual.

.PARAMETER SshHost
    The ssh target of the server. Also accepted as -Host.

.PARAMETER Ref
    The commit, branch or tag to deploy. Given explicitly, a dirty working tree is allowed
    (only the commit is deployed, not the uncommitted changes).

.PARAMETER SkipBackup
    Do not back up the database before the update.

.PARAMETER SkipAdmin
    Do not reinstall mtee-remote-admin from the archive (the installed one is used).

.PARAMETER DryRun
    Make the local archive and print the remote commands, without running them. Nothing is sent.

.EXAMPLE
    pwsh -File scripts/deploy_server.ps1 -DryRun

.EXAMPLE
    pwsh -File scripts/deploy_server.ps1 -Host me@192.168.1.10
#>
[CmdletBinding()]
param(
    [Alias('Host')]
    # Defaults to the MTEE_REMOTE_DEPLOY_HOST environment variable (user@address).
    [string]$SshHost = $env:MTEE_REMOTE_DEPLOY_HOST,
    [string]$Ref = 'HEAD',
    [switch]$SkipBackup,
    [switch]$SkipAdmin,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if (-not $SshHost) {
    Write-Error 'Name the server: -Host user@address, or set MTEE_REMOTE_DEPLOY_HOST.'
    exit 1
}

$Repo = 'foliarn/mtee-remote'
$Root = Split-Path -Parent $PSScriptRoot
$RefGiven = $PSBoundParameters.ContainsKey('Ref')
# Relative to the home folder of the server user (scp and the remote commands both use it).
$Incoming = '.local/share/mtee-remote/incoming'
$CfgLine = 'cfg="${MTEE_REMOTE_CONFIG:-$HOME/.config/mtee-remote}"'
$exitCode = 0
$tempDir = $null

function Show-Step {
    param([int]$Number, [string]$Title)
    Write-Host ''
    Write-Host "[$Number] $Title"
}

function Stop-Deploy {
    param([string]$Step, [string]$Detail)
    throw "stopped at the step '$Step': $Detail"
}

function Get-RemotePath {
    param([string]$Name)
    return '"$HOME/' + $Incoming + '/' + $Name + '"'
}

# One ssh call per step. The script goes to `sh -s` on stdin, so no quoting reaches the shell
# of this PC. Every script starts with `set -e`: the first failing command ends the step.
function Invoke-Remote {
    param([string]$Step, [string[]]$Lines)
    $script = (@('set -e') + $Lines) -join "`n"
    $script += "`n"
    if ($DryRun) {
        Write-Host ('    ssh ' + $SshHost + ' "sh -s"   # this script is read from stdin:')
        foreach ($line in $Lines) { Write-Host ('      ' + $line) }
        return @()
    }
    $output = $script | & ssh $SshHost 'sh -s'
    if ($LASTEXITCODE -ne 0) { Stop-Deploy $Step "ssh exited with code $LASTEXITCODE." }
    return @($output)
}

try {
    # 1. The commit ---------------------------------------------------------------------------
    Show-Step 1 'Commit'
    $dirty = @(& git -C $Root status --porcelain)
    if ($LASTEXITCODE -ne 0) { Stop-Deploy 'commit' 'git status failed.' }
    if ($dirty.Count -gt 0 -and -not $RefGiven) {
        Stop-Deploy 'commit' ("the working tree has $($dirty.Count) uncommitted path(s). Commit " +
            'them, or give -Ref to deploy a commit on purpose.')
    }
    if ($dirty.Count -gt 0) {
        Write-Warning 'The working tree has uncommitted changes: only the commit is deployed.'
    }
    $sha = (& git -C $Root rev-parse --verify --quiet "$Ref^{commit}")
    if ($LASTEXITCODE -ne 0 -or -not $sha) { Stop-Deploy 'commit' "'$Ref' is not a commit." }
    $sha = $sha.Trim()
    $short = $sha.Substring(0, 8)
    $subject = (& git -C $Root log -1 --format=%s $sha).Trim()
    $archiveName = "mtee-remote-$short.tar.gz"
    Write-Host "    $sha"
    Write-Host "    $subject"

    # 2. The archive --------------------------------------------------------------------------
    Show-Step 2 'Archive of the commit'
    $tempDir = Join-Path ([IO.Path]::GetTempPath()) ('mtee-remote-deploy-' + [guid]::NewGuid().ToString('N'))
    $archive = Join-Path $tempDir $archiveName
    if ($DryRun) {
        Write-Host ('    git -C ' + $Root + ' archive --format=tar.gz --prefix=mtee-remote/ --output=' +
            $archive + ' ' + $sha)
    }
    New-Item -ItemType Directory -Path $tempDir | Out-Null
    & git -C $Root archive --format=tar.gz --prefix=mtee-remote/ --output=$archive $sha
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $archive)) {
        Stop-Deploy 'archive' 'git archive failed.'
    }
    $listing = @(& tar -tzf $archive)
    if ($LASTEXITCODE -ne 0) { Stop-Deploy 'archive' 'the archive cannot be read back.' }
    if (-not ($listing -contains 'mtee-remote/server/compose.yaml')) {
        Stop-Deploy 'archive' 'the archive holds no server/compose.yaml.'
    }
    $size = [math]::Round((Get-Item -LiteralPath $archive).Length / 1MB, 2)
    Write-Host "    $archive ($size MB, $($listing.Count) entries)"

    # 3 and 4. The incoming folder and the copy -----------------------------------------------
    Show-Step 3 'Incoming folder on the server'
    Invoke-Remote 'incoming folder' @('mkdir -p "$HOME/' + $Incoming + '"') | Out-Null

    Show-Step 4 'Copy the archive to the server'
    if ($DryRun) {
        Write-Host ('    scp ' + $archive + ' ' + $SshHost + ':' + $Incoming + '/' + $archiveName)
    } else {
        & scp $archive "${SshHost}:$Incoming/$archiveName"
        if ($LASTEXITCODE -ne 0) { Stop-Deploy 'copy' "scp exited with code $LASTEXITCODE." }
    }

    # 5. Backup -------------------------------------------------------------------------------
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
    $backupName = "mtee-remote-$stamp-before-deploy-$short.db"
    $backupLine = 'skipped (-SkipBackup)'
    Show-Step 5 'Backup of the database'
    if ($SkipBackup) {
        Write-Host '    skipped (-SkipBackup)'
    } else {
        $python = @'
import os, sqlite3, sys
source = "/data/mtee-remote.db"
target = "/data/db-backups/__NAME__"
os.makedirs(os.path.dirname(target), exist_ok=True)
db = sqlite3.connect(source)
copy = sqlite3.connect(target)
db.backup(copy)
copy.close()
db.close()
check = sqlite3.connect(target)
result = check.execute("PRAGMA integrity_check").fetchone()[0]
check.close()
print(target)
print("integrity_check: " + result)
sys.exit(0 if result == "ok" else 1)
'@
        $python = $python.Replace('__NAME__', $backupName)
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($python))
        $lines = Invoke-Remote 'backup' @(
            'docker exec mtee-remote python -c "$(echo ' + $encoded + ' | base64 -d)"'
        )
        if (-not $DryRun) {
            if (-not (@($lines) -contains 'integrity_check: ok')) {
                Stop-Deploy 'backup' 'the copy of the database does not pass its integrity check.'
            }
            $backupLine = "$backupName (container /data/db-backups, integrity ok)"
        } else {
            $backupLine = "$backupName (container /data/db-backups)"
        }
    }

    # 6. Admin tool ---------------------------------------------------------------------------
    Show-Step 6 'Reinstall mtee-remote-admin from the archive'
    if ($SkipAdmin) {
        Write-Host '    skipped (-SkipAdmin)'
    } else {
        $unpack = '"$HOME/' + $Incoming + '/unpacked-' + $short + '"'
        Invoke-Remote 'admin tool' @(
            "unpack=$unpack",
            'rm -rf "$unpack" && mkdir -p "$unpack"',
            ('tar -xzf ' + (Get-RemotePath $archiveName) + ' -C "$unpack"'),
            '"$HOME/.local/bin/uv" tool install --force --reinstall "$unpack/mtee-remote/server/admin"',
            'rm -rf "$unpack"',
            '"$HOME/.local/bin/mtee-remote-admin" --version'
        ) | ForEach-Object { Write-Host "    $_" }
    }

    # 7. Update -------------------------------------------------------------------------------
    Show-Step 7 'Update the server (rebuild, restart, wait for /health)'
    $updated = Invoke-Remote 'update' @(
        '"$HOME/.local/bin/mtee-remote-admin" --update-from ' + (Get-RemotePath $archiveName)
    )
    $updated | ForEach-Object { Write-Host "    $_" }

    # 8. Settings -----------------------------------------------------------------------------
    Show-Step 8 'Record the source in admin.json'
    $adminJson = '{"repo": "' + $Repo + '", "ref": "' + $sha + '"}'
    Invoke-Remote 'settings' @(
        $CfgLine,
        'mkdir -p "$cfg"',
        "printf '%s\n' '$adminJson' > ""`$cfg/admin.json.part""",
        'mv "$cfg/admin.json.part" "$cfg/admin.json"',
        'cat "$cfg/admin.json"'
    ) | ForEach-Object { Write-Host "    $_" }

    # 9. Health -------------------------------------------------------------------------------
    Show-Step 9 'Health'
    $health = Invoke-Remote 'health' @(
        $CfgLine,
        'bind=$(sed -n ''s/^BIND_ADDRESS=//p'' "$cfg/server.env" | tail -n 1)',
        'port=$(sed -n ''s/^PORT=//p'' "$cfg/server.env" | tail -n 1)',
        'case "$bind" in ""|0.0.0.0|localhost) bind=127.0.0.1 ;; esac',
        'curl -fsS "http://$bind:${port:-8080}/health"'
    )
    $healthText = if ($DryRun) { '(dry run: not checked)' } else { ($health -join ' ').Trim() }

    Write-Host ''
    if ($DryRun) {
        Write-Host "Dry run: nothing was sent to $SshHost. The archive is kept at $archive."
    } else {
        Write-Host "Deployed $short ($subject) to $SshHost."
    }
    Write-Host "  commit  $sha"
    Write-Host "  backup  $backupLine"
    Write-Host "  health  $healthText"
}
catch {
    [Console]::Error.WriteLine('deploy_server: ' + $_.Exception.Message)
    $exitCode = 1
}
finally {
    if ($tempDir -and -not $DryRun -and (Test-Path -LiteralPath $tempDir)) {
        Remove-Item -LiteralPath $tempDir -Recurse -Force
    }
}

exit $exitCode
