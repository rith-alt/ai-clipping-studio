@echo off
rem ============================================================================================
rem  AI Clipping Studio - one double-click setup for Windows 10/11.
rem  Downloads portable copies of every tool from their OFFICIAL sources, checks each file's
rem  SHA-256, and puts everything in ONE folder (default C:\ClipStudio-app). Nothing is installed
rem  into Windows, no admin rights are needed, and the Windows PATH and settings are not changed.
rem  Run it again any time: it skips what is already there and continues where it stopped.
rem ============================================================================================
setlocal
title AI Clipping Studio setup
set "CS_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$m = '#PS' + '-START'; $s = [IO.File]::ReadAllText($env:CS_SELF); iex $s.Substring($s.IndexOf($m))"
set "RC=%ERRORLEVEL%"
echo.
if not "%CLIPSTUDIO_SETUP_NOPAUSE%"=="1" pause
exit /b %RC%

#PS-START
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

function Say($t, $c = 'Gray') { Write-Host $t -ForegroundColor $c }
function Fail($what, $todo) {
    Say ''
    Say "Setup stopped: $what" 'Red'
    Say "What to do: $todo" 'Yellow'
    Say 'Everything already downloaded is kept. Double-click ClipStudio-Setup.bat again to continue.' 'Yellow'
    exit 1
}

# ---------------------------------------------------------------- the tools (official sources + SHA-256)
$Repo = if ($env:CLIPSTUDIO_SETUP_REPO) { $env:CLIPSTUDIO_SETUP_REPO } else { 'https://github.com/rith-alt/ai-clipping-studio.git' }
$Items = @(
  @{ Key='git'; Label='Git (gets the studio and its updates)'; MB=38;
     File='MinGit-2.56.1-64-bit.zip'; Sha='4a92850b6e917da4fd010669b614b55dccf5b0ec333a534cc4be4700dfefdafd';
     Url='https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.1/MinGit-2.56.1-64-bit.zip';
     Dest='git'; Sub=''; Check='git\cmd\git.exe' },
  @{ Key='python'; Label='Python 3.13 (runs the studio)'; MB=14;
     File='python.3.13.17.nupkg'; Sha='dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5';
     Url='https://api.nuget.org/v3-flatcontainer/python/3.13.17/python.3.13.17.nupkg';
     Dest='python'; Sub='tools'; Check='python\python.exe' },
  @{ Key='ffmpeg'; Label='FFmpeg (cuts and renders the clips)'; MB=246;
     File='ffmpeg-9.0.2-full_build.zip'; Sha='759d0a9831c436a0eb331ad36f236c06cb04aaa0005da46571f0e9d3d9206f6b';
     Url='https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-full_build.zip';
     Dest='ffmpeg'; Sub='ffmpeg-9.0.2-full_build'; Check='ffmpeg\bin\ffmpeg.exe' },
  @{ Key='streamlink'; Label='Streamlink (records live streams)'; MB=81;
     File='streamlink-8.6.3-1-py315-x86_64.zip'; Sha='3b1f1470d4b135080a8107ca2917379ca3ff5acadbcdc215568b79eea1450497';
     Url='https://github.com/streamlink/windows-builds/releases/download/8.6.3-1/streamlink-8.6.3-1-py315-x86_64.zip';
     Dest='streamlink'; Sub='streamlink-8.6.3-1-py315-x86_64'; Check='streamlink\bin\streamlink.exe' },
  @{ Key='node'; Label='Node.js (reads Twitch chat)'; MB=39;
     File='node-v26.13.1-win-x64.zip'; Sha='e2edda75bfb089654705cf65a13b58933bfd5f57148e8ebda916f58a2474f1f7';
     Url='https://nodejs.org/dist/v26.13.1/node-v26.13.1-win-x64.zip';
     Dest='node'; Sub='node-v26.13.1-win-x64'; Check='node\node.exe' },
  @{ Key='tdl'; Label='TwitchDownloader (past streams and their chat)'; MB=50;
     File='TwitchDownloaderCLI-1.56.5-Windows-x64.zip'; Sha='8b1b0695f2b1b6bf0d2535fab4b84032951cded8cf4078dfdf4d58e391c813a0';
     Url='https://github.com/lay295/TwitchDownloader/releases/download/1.56.5/TwitchDownloaderCLI-1.56.5-Windows-x64.zip';
     Dest='twitchdownloader'; Sub=''; Check='TwitchDownloaderCLI.exe'; CopyExe='TwitchDownloaderCLI.exe' },
  @{ Key='whisper'; Label='the caption tool (whisper.cpp)'; MB=9;
     File='whisper-bin-x64.zip'; Sha='6ba69e3482d7826214f90a6a9c84ca07782aec1e1d0c6a7c30c994fd5d816ccb';
     Url='https://github.com/ggml-org/whisper.cpp/releases/download/b5454/whisper-bin-x64.zip';
     Dest='whisper\bin'; Sub=''; Check='whisper\bin\Release\whisper-cli.exe' },
  @{ Key='model'; Label='the English caption model (ggml-base.en)'; MB=141;
     File='ggml-base.en.bin'; Sha='a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002';
     Url='https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin';
     Dest='whisper\models'; Raw=$true; Check='whisper\models\ggml-base.en.bin' },
  @{ Key='yunet'; Label='the face finder model (YuNet)'; MB=1;
     File='face_detection_yunet_2023mar.onnx'; Sha='8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4';
     Url='https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx';
     Dest='models'; Raw=$true; Check='models\face_detection_yunet_2023mar.onnx' }
)
$Total = $Items.Count + 3

# ---------------------------------------------------------------- where to put it
Say ''
Say 'AI Clipping Studio setup' 'Cyan'
Say 'Everything goes into ONE folder. Nothing is installed into Windows and no settings are changed.'
# PC check in plain words (an "8 GB" laptop shows about 7.2-7.9 GB usable)
try {
    $ramGB = [math]::Round((Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).TotalPhysicalMemory / 1GB, 1)
    if ($ramGB -lt 6) { Say "PC check: $ramGB GB memory. That is too little: the studio needs at least 8 GB. Setup goes on, but clips will be very slow." 'Yellow' }
    elseif ($ramGB -lt 12) { Say "PC check: 8 GB memory ($ramGB GB usable). Works, clips are a bit slower. 16 GB is smoother." }
    else { Say "PC check: $ramGB GB memory. Good, clips are made quickly." 'Green' }
} catch {}
$Root = $env:CLIPSTUDIO_SETUP_DIR
if (-not $Root) {
    Say ''
    $ans = Read-Host 'Folder for the studio (press Enter for C:\ClipStudio-app)'
    $Root = if ($ans.Trim()) { $ans.Trim().Trim('"') } else { 'C:\ClipStudio-app' }
}
if ($Root -match 'OneDrive') {
    Say 'Note: this folder is inside OneDrive. OneDrive would try to upload many GB of recordings. A folder like C:\ClipStudio-app is better.' 'Yellow'
}
try { New-Item -ItemType Directory -Force -Path $Root | Out-Null } catch { Fail "could not make the folder $Root." 'Choose another folder, for example one inside your Documents folder.' }
$Root  = (Resolve-Path $Root).Path
$Tools = Join-Path $Root 'tools'
$App   = Join-Path $Root 'app'
$Dl    = Join-Path $Root 'downloads'
$Done  = Join-Path $Tools '.done'
New-Item -ItemType Directory -Force -Path $Tools, $Dl, $Done | Out-Null
Set-Content -Path (Join-Path $Tools 'clipstudio-tools.txt') -Value 'Portable tools made by ClipStudio-Setup.bat. The studio uses this folder first.' -Encoding ASCII
Say "Folder: $Root"

try {
    $drive = Get-PSDrive -Name ($Root.Substring(0, 1)) -ErrorAction Stop
    if ($drive.Free -lt 3GB) { Fail ("only {0:N1} GB free on drive {1}:." -f ($drive.Free / 1GB), $drive.Name) 'Free at least 3 GB (the tools need about 1.5 GB, plus room for clips), then run setup again.' }
} catch [System.Management.Automation.ItemNotFoundException] {}

# ---------------------------------------------------------------- helpers
function Get-Sha($f) { (Get-FileHash -Algorithm SHA256 -LiteralPath $f).Hash.ToLower() }

function Download($it) {
    $dest = Join-Path $Dl $it.File
    if ((Test-Path -LiteralPath $dest) -and ((Get-Sha $dest) -eq $it.Sha)) { return $dest }
    if ($env:CLIPSTUDIO_SETUP_CACHE) {                      # test runs: reuse files checked earlier
        $c = Join-Path $env:CLIPSTUDIO_SETUP_CACHE $it.File
        if ((Test-Path -LiteralPath $c) -and ((Get-Sha $c) -eq $it.Sha)) { Copy-Item -LiteralPath $c $dest -Force; return $dest }
    }
    $part = "$dest.part"
    $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
    $ok = $false
    for ($try = 1; $try -le 3 -and -not $ok; $try++) {
        if (Test-Path $curl) {
            & $curl -L --fail --retry 3 --retry-delay 5 -C - --progress-bar -o $part $it.Url
            $ok = ($LASTEXITCODE -eq 0)
        } else {
            try { Invoke-WebRequest -Uri $it.Url -OutFile $part -UseBasicParsing; $ok = $true } catch { $ok = $false }
        }
        if (-not $ok) {
            Say "  Download problem (try $try of 3). Trying again..." 'Yellow'
            if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }   # start that file fresh
            Start-Sleep -Seconds 5
        }
    }
    if (-not $ok) { Fail "could not download $($it.Label)." 'Check that the internet works (open any website), then run setup again.' }
    $got = Get-Sha $part
    if ($got -ne $it.Sha) {
        Remove-Item -LiteralPath $part -Force
        Fail "the downloaded file for $($it.Label) is damaged or not the official one (SHA-256 check failed)." 'Run setup again to download it fresh. If it keeps failing, tell the person who sent you the studio.'
    }
    Move-Item -LiteralPath $part $dest -Force
    return $dest
}

function Unpack($zip, $it) {
    $target = Join-Path $Tools $it.Dest
    $tmp = Join-Path $Tools ("_unpack_" + $it.Key)
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    $tar = Join-Path $env:SystemRoot 'System32\tar.exe'
    $copy = $zip
    if ($zip -like '*.nupkg') { $copy = Join-Path $tmp 'pkg.zip'; Copy-Item -LiteralPath $zip $copy }
    $done = $false
    if (Test-Path $tar) { & $tar -xf $copy -C $tmp 2>$null; $done = ($LASTEXITCODE -eq 0) }
    if (-not $done) { Expand-Archive -LiteralPath $copy -DestinationPath $tmp -Force }
    $src = if ($it.Sub) { Join-Path $tmp $it.Sub } else { $tmp }
    if (-not (Test-Path $src)) { Fail "the $($it.Label) package looks different than expected." 'Tell the person who sent you the studio (the setup needs an update).' }
    if ($it.CopyExe) {
        Copy-Item -LiteralPath (Join-Path $src $it.CopyExe) (Join-Path $Tools $it.CopyExe) -Force
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        Get-ChildItem -LiteralPath $src -Filter '*.txt' | Copy-Item -Destination $target -Force   # licence files
    } else {
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
        Move-Item -LiteralPath $src $target
    }
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
}

# ---------------------------------------------------------------- steps 1..9: tools
$n = 0
foreach ($it in $Items) {
    $n++
    $mark = Join-Path $Done ($it.Key + '.ok')
    $check = Join-Path $Tools $it.Check
    if ((Test-Path -LiteralPath $check) -and (Test-Path $mark) -and ((Get-Content $mark -Raw).Trim() -eq $it.Sha)) {
        Say ("Step {0} of {1}: {2} is already there." -f $n, $Total, $it.Label) 'DarkGray'
        continue
    }
    Say ("Step {0} of {1}: downloading {2}, {3} MB..." -f $n, $Total, $it.Label, $it.MB) 'White'
    $f = Download $it
    try {
        if ($it.Raw) {
            $d = Join-Path $Tools $it.Dest
            New-Item -ItemType Directory -Force -Path $d | Out-Null
            Copy-Item -LiteralPath $f (Join-Path $d $it.File) -Force
        } else {
            Say '  Unpacking...'
            Unpack $f $it
        }
    } catch { Fail "could not unpack $($it.Label): $($_.Exception.Message)" 'Close other programs that may use this folder (and the studio, if it is open), then run setup again.' }
    if (-not (Test-Path -LiteralPath $check)) { Fail "$($it.Label) is missing after unpacking ($check)." 'Run setup again. If it keeps failing, your antivirus may have removed the file: allow it and run setup again.' }
    Set-Content -Path $mark -Value $it.Sha -Encoding ASCII
    Say '  Done.' 'Green'
}

$Git = Join-Path $Tools 'git\cmd\git.exe'
$Py  = Join-Path $Tools 'python\python.exe'
# the studio's own tools first, only inside this window (Windows PATH is not changed)
$front = (@('git\cmd', 'python', 'ffmpeg\bin', 'node', 'streamlink\bin') | ForEach-Object { Join-Path $Tools $_ }) -join ';'
$env:PATH = "$front;$env:PATH"

# ---------------------------------------------------------------- step 10: the studio code
$n++
Say ("Step {0} of {1}: getting the studio itself..." -f $n, $Total) 'White'
if (Test-Path (Join-Path $App '.git')) {
    & $Git -C $App -c credential.helper=manager pull --ff-only
    if ($LASTEXITCODE -ne 0) { Say '  Could not get the newest version right now (the studio you have still works). It updates itself later.' 'Yellow' }
} else {
    if ((Test-Path $App) -and (Get-ChildItem $App -Force | Select-Object -First 1)) {
        Fail "the folder $App already has files but is not a studio copy." "Rename or empty that folder, then run setup again."
    }
    Say '  If a GitHub sign-in window or browser page opens, sign in with the GitHub account that was invited to the studio.' 'Cyan'
    & $Git -c credential.helper=manager clone $Repo $App
    if ($LASTEXITCODE -ne 0) {
        Fail 'could not get the studio from GitHub.' 'Check the internet, and that you signed in with the GitHub account that has access to the studio. Then run setup again.'
    }
    & $Git -C $App config credential.helper manager
}
Say '  Done.' 'Green'

# ---------------------------------------------------------------- step 11: Python packages
$n++
Say ("Step {0} of {1}: installing the studio's Python packages (about 150 MB, from pypi.org)..." -f $n, $Total) 'White'
$VPy = Join-Path $App '.venv\Scripts\python.exe'
$req = Join-Path $App 'requirements.txt'
$reqMark = Join-Path $App '.venv\clipstudio-requirements.sha256'
$reqSha = if (Test-Path $req) { Get-Sha $req } else { '' }
if ((Test-Path $VPy) -and (Test-Path $reqMark) -and ((Get-Content $reqMark -Raw).Trim() -eq $reqSha)) {
    Say '  Already installed.' 'DarkGray'
} else {
    if (-not (Test-Path $VPy)) {
        & $Py -m venv (Join-Path $App '.venv')
        if ($LASTEXITCODE -ne 0) { Fail 'could not make the Python environment (.venv).' 'Run setup again. If it keeps failing, delete the folder app\.venv and run setup again.' }
    }
    Push-Location $App
    & $VPy -m pip install --disable-pip-version-check --no-input -r requirements.txt
    $pipOk = ($LASTEXITCODE -eq 0)
    Pop-Location
    if (-not $pipOk) { Fail 'the Python packages could not be installed.' 'Check the internet, then run setup again.' }
    Set-Content -Path $reqMark -Value $reqSha -Encoding ASCII
}
Say '  Done.' 'Green'

# ---------------------------------------------------------------- step 12: desktop shortcut
$n++
Say ("Step {0} of {1}: putting the 'Clipping Studio' icon on your desktop..." -f $n, $Total) 'White'
$desk = if ($env:CLIPSTUDIO_SETUP_SHORTCUT_DIR) { $env:CLIPSTUDIO_SETUP_SHORTCUT_DIR } else { [Environment]::GetFolderPath('Desktop') }
try {
    $sh = New-Object -ComObject WScript.Shell
    $lnk = $sh.CreateShortcut((Join-Path $desk 'Clipping Studio.lnk'))
    $lnk.TargetPath = Join-Path $App 'start_studio.bat'
    $lnk.WorkingDirectory = $App
    $lnk.Description = 'Start AI Clipping Studio'
    $ico = Join-Path $App 'studio\static\icon.ico'
    if (Test-Path $ico) { $lnk.IconLocation = $ico } else { $lnk.IconLocation = "$Py,0" }
    $lnk.Save()
} catch { Fail 'could not make the desktop icon.' "Start the studio by double-clicking start_studio.bat in $App." }
Say '  Done.' 'Green'

# quick check that the main tools start
$bad = @()
foreach ($t in @(@('ffmpeg\bin\ffmpeg.exe', '-version'), @('node\node.exe', '--version'), @('python\python.exe', '--version'), @('git\cmd\git.exe', '--version'))) {
    $exe = Join-Path $Tools $t[0]
    try { & $exe $t[1] *> $null; if ($LASTEXITCODE -ne 0) { $bad += $t[0] } } catch { $bad += $t[0] }
}
Say ''
if ($bad.Count) { Say ("Setup finished, but these did not start: {0}. Run setup again; if it stays, your antivirus may block them." -f ($bad -join ', ')) 'Yellow' }
else { Say 'All done! Double-click "Clipping Studio" on your desktop to start.' 'Green' }
Say 'The first start asks you to choose a password. The welcome guide then helps you add your first streamer.'
exit 0
