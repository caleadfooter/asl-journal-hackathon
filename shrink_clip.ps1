# Makes a small, silent copy of the sample clip for the public page. Nothing to install:
# it uses the video encoder built into Windows. The original is only read.
# Run with Windows PowerShell 5.1:  powershell -ExecutionPolicy Bypass -File shrink_clip.ps1
param([int]$Height = 540, [int]$Bitrate = 900000)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Transcoding.MediaTranscoder, Windows.Media, ContentType = WindowsRuntime]
$null = [Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media, ContentType = WindowsRuntime]
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods()
$asOp = $methods | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$asRun = $methods | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncActionWithProgress`1' } | Select-Object -First 1
function Wait-Op($op, [type]$type) { $t = $asOp.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(); $t.Result }

$clips = @(Get-ChildItem (Join-Path $PSScriptRoot 'sample') -File | Where-Object Extension -in '.mp4', '.mov')
if ($clips.Count -ne 1) { throw "Expected one .mp4 or .mov in sample, found $($clips.Count)." }
$outDir = Join-Path $PSScriptRoot 'data\public'
$null = New-Item -ItemType Directory -Force $outDir
$in = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($clips[0].FullName)) ([Windows.Storage.StorageFile])
$folder = Wait-Op ([Windows.Storage.StorageFolder, Windows.Storage, ContentType = WindowsRuntime]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
$out = Wait-Op ($folder.CreateFileAsync('sample.mp4', [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
$src = Wait-Op ([Windows.Media.MediaProperties.MediaEncodingProfile]::CreateFromFileAsync($in)) ([Windows.Media.MediaProperties.MediaEncodingProfile])
"Source: $($src.Video.Width)x$($src.Video.Height), $($src.Video.FrameRate.Numerator)/$($src.Video.FrameRate.Denominator) fps"

$p = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::HD720p)
$p.Audio = $null
$p.Video.Height = $Height
$p.Video.Width = [int]([math]::Round($src.Video.Width * $Height / $src.Video.Height / 2) * 2)
$p.Video.Bitrate = $Bitrate
$p.Video.FrameRate.Numerator = $src.Video.FrameRate.Numerator
$p.Video.FrameRate.Denominator = $src.Video.FrameRate.Denominator
$tc = New-Object Windows.Media.Transcoding.MediaTranscoder
$ready = Wait-Op ($tc.PrepareFileTranscodeAsync($in, $out, $p)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
if (-not $ready.CanTranscode) { throw "Windows cannot convert this clip: $($ready.FailureReason)" }
$asRun.MakeGenericMethod([double]).Invoke($null, @($ready.TranscodeAsync())).Wait()
"Made data/public/sample.mp4, $([math]::Round((Get-Item (Join-Path $outDir 'sample.mp4')).Length / 1MB, 1)) MB, $($p.Video.Width)x$Height"
