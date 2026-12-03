param(
    [Parameter(Mandatory=$true)]
    [string]$Commit
)

$ErrorActionPreference = "Stop"

if ((git branch --show-current) -ne "demo/phase03-eks-canary") {
    throw "Incorrect rollback branch."
}

if (@(git status --porcelain).Count -ne 0) {
    throw "Working tree is not clean."
}

$target = git rev-parse --verify "$Commit^{commit}"
if ($LASTEXITCODE -ne 0) {
    throw "Invalid commit."
}

$head = git rev-parse HEAD

if ($target -ne $head) {
    throw "Only the latest deployment commit may be reverted."
}

$files = @(git diff-tree --no-commit-id --name-only -r $target)

if ($files.Count -ne 1 -or
    $files[0] -ne "infra/phase03-canary/values-eks.yaml") {
    throw "Rollback must contain only the isolated deployment values."
}

git revert --no-edit $target

if ($LASTEXITCODE -ne 0) {
    throw "Git revert failed."
}

git log -2 --oneline

Write-Host "Revert commit created locally."
Write-Host "Review before pushing. No automatic push performed."