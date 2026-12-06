# 把本项目的三个 Skill 安装到 DSH 的 skill 目录，让 DSH 能自动发现。
#
# 用法：
#   pwsh -File .\scripts\install_skills.ps1 -WhatIf     # 先看会做什么
#   pwsh -File .\scripts\install_skills.ps1             # 复制安装（不覆盖已有）
#   pwsh -File .\scripts\install_skills.ps1 -Force      # 覆盖
#
# 只做复制，不建符号链接/junction，避免删除项目目录时连带删掉 DSH 的 skill。

[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$Force,
    [string]$Target = (Join-Path $env:USERPROFILE '.dsh\skills')
)

$ErrorActionPreference = 'Stop'
$repoSkills = Join-Path $PSScriptRoot '..\skills' | Resolve-Path
$names = 'pcb-art-director', 'pcb-art-pipeline', 'pcb-eda-builder', 'pcb-batch-paint'

if (-not (Test-Path $Target)) {
    Write-Host "创建目标目录 $Target"
    if ($PSCmdlet.ShouldProcess($Target, '创建目录')) {
        New-Item -ItemType Directory -Path $Target -Force | Out-Null
    }
}

foreach ($name in $names) {
    $src = Join-Path $repoSkills $name
    $dst = Join-Path $Target $name
    if (-not (Test-Path (Join-Path $src 'SKILL.md'))) {
        Write-Warning "跳过 $name：缺少 SKILL.md"
        continue
    }
    if (Test-Path $dst) {
        if (-not $Force) {
            Write-Host "跳过 $name：已存在（用 -Force 覆盖）"
            continue
        }
        if ($PSCmdlet.ShouldProcess($dst, '删除并重新安装')) {
            Remove-Item -Recurse -Force $dst
        }
    }
    if ($PSCmdlet.ShouldProcess($dst, '复制 skill')) {
        Copy-Item -Recurse -Force $src $dst
        Write-Host "已安装 $name → $dst"
    }
}

Write-Host ''
Write-Host '装完后重启 DSH 会话，或在会话里用 /skills 确认能看到新的三个 skill。'
