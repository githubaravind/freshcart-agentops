<#
  Step 2b - create the agent-fix label and the five demo bug issues on GitHub.

  Needs GITHUB_TOKEN and GITHUB_REPO in .env (fine-grained token, this repo only,
  permissions: Contents, Issues, Pull requests = Read and write).

  Usage (from D:\Grocery store):
    powershell -ExecutionPolicy Bypass -File scripts\step2-create-issues.ps1

  Safe to run twice: existing issues (same title) are skipped.
  The agent-fix label is created but NOT added to the issues - adding it later
  is what hands an issue to the AI agent.
#>
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Set-Location (Split-Path $PSScriptRoot -Parent)

function Fail($message) {
    Write-Host "ERROR: $message" -ForegroundColor Red
    exit 1
}

# ---- read .env
if (-not (Test-Path ".env")) { Fail "No .env file. Run:  Copy-Item .env.example .env   then fill in GITHUB_TOKEN and GITHUB_REPO." }
$cfg = @{}
foreach ($line in Get-Content ".env") {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        $cfg[$matches[1]] = $matches[2].Trim().Trim('"').Trim("'")
    }
}
$token = $cfg["GITHUB_TOKEN"]
$repo = $cfg["GITHUB_REPO"]
if (-not $token) { Fail "GITHUB_TOKEN is empty in .env" }
if (-not $repo -or $repo -like "your-github-username/*") { Fail "Set GITHUB_REPO in .env, e.g. amitbhat/freshcart-agentops" }

$headers = @{
    "Authorization"        = "Bearer $token"
    "Accept"               = "application/vnd.github+json"
    "X-GitHub-Api-Version" = "2022-11-28"
    "User-Agent"           = "freshcart-setup"
}

function Invoke-GitHub($Method, $Path, $Body = $null) {
    $uri = "https://api.github.com$Path"
    if ($Body) {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 5))
        return Invoke-RestMethod -Method $Method -Uri $uri -Headers $headers -Body $bytes -ContentType "application/json; charset=utf-8"
    }
    return Invoke-RestMethod -Method $Method -Uri $uri -Headers $headers
}

# ---- check access
try {
    $info = Invoke-GitHub GET "/repos/$repo"
    Write-Host "Connected to $($info.full_name)" -ForegroundColor Green
} catch {
    Fail "Cannot reach $repo with this token. Check GITHUB_REPO and that the token has access to this repo. ($($_.Exception.Message))"
}

# ---- labels
$labels = @(
    @{ name = "agent-fix"; color = "1f7a4d"; description = "Hand this issue to the AI fixer agent" },
    @{ name = "bug"; color = "d73a4a"; description = "Something isn't working" }
)
foreach ($label in $labels) {
    try {
        Invoke-GitHub GET "/repos/$repo/labels/$($label.name)" | Out-Null
        Write-Host "Label '$($label.name)' already exists"
    } catch {
        Invoke-GitHub POST "/repos/$repo/labels" $label | Out-Null
        Write-Host "Created label '$($label.name)'" -ForegroundColor Green
    }
}

# ---- issues (symptoms only, written like a customer / on-call engineer would)
$issues = @(
    @{
        title = "Checkout crashes when the cart has Alphonso Mangoes"
        body  = @'
Customers report "Checkout failed - our team has been alerted" whenever the cart contains **Alphonso Mangoes**. Other carts check out fine.

Grafana shows HTTP 500s on `POST /api/checkout`; the error toast includes a trace ID.

**Steps to reproduce**
1. Add Alphonso Mangoes to the cart
2. Enter a name and click Place order

**Expected:** the order is placed.
**Actual:** HTTP 500.
'@
    },
    @{
        title = "SAVE10 discount gives only Rs 10 off instead of 10%"
        body  = @'
The homepage promises "SAVE10 for 10% off". On a Rs 1,000 cart the discount line shows -Rs 10 instead of -Rs 100. FRESH20 looks wrong in the same way.

**Expected:** SAVE10 takes 10% off the item total (FRESH20 takes 20%, capped at Rs 150).
'@
    },
    @{
        title = "Order of exactly Rs 500 is still charged delivery"
        body  = @'
The site says "Free delivery on orders of Rs 500 or more", but a cart that comes to exactly Rs 500 (after discounts) is still charged Rs 40 delivery.
'@
    },
    @{
        title = "Product search is case-sensitive"
        body  = @'
Searching `milk` returns no products, but `Milk` returns Toned Milk. Same for `tomatoes` vs `Tomatoes`. Search should ignore upper/lower case.
'@
    },
    @{
        title = "API accepts negative and huge item quantities"
        body  = @'
`POST /api/cart/quote` and `POST /api/checkout` accept `"quantity": -3`, producing a negative bill and *increasing* stock.

```
curl -X POST http://localhost:8000/api/cart/quote -H "Content-Type: application/json" -d "{\"items\":[{\"sku\":\"VEG-TOM-1\",\"quantity\":-3}]}"
```

**Expected:** quantities must be between 1 and 20; anything else is rejected with HTTP 422.
'@
    }
)

$existing = @(Invoke-GitHub GET "/repos/$repo/issues?state=all&per_page=100" | ForEach-Object { $_.title })
foreach ($issue in $issues) {
    if ($existing -contains $issue.title) {
        Write-Host "Skipped (exists): $($issue.title)" -ForegroundColor Yellow
        continue
    }
    $created = Invoke-GitHub POST "/repos/$repo/issues" @{ title = $issue.title; body = $issue.body; labels = @("bug") }
    Write-Host "Created #$($created.number): $($issue.title)" -ForegroundColor Green
}

Write-Host ""
Write-Host "Done. See them at https://github.com/$repo/issues" -ForegroundColor Green
Write-Host "Do NOT add the agent-fix label yet - that is the demo moment in Step 3."
