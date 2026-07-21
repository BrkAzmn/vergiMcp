# Azure Container Apps dağıtım rehberi

Bu rehber GitHub’daki `BrkAzmn/vergiMcp` deposunu Azure Container Apps üzerinde
HTTPS ve API anahtarıyla çalıştırır. Son MCP adresi
`https://<AZURE_FQDN>/mcp` olacaktır.

## Değerleri nereye yazacaksınız?

| Değer | Konum | GitHub’a yazılır mı? |
|---|---|---:|
| Uygulama kaynak kodu ve `Dockerfile` | GitHub deposu | Evet |
| `VERGI_MCP_API_KEY` gerçek değeri | Azure Container Apps **Secret** | Hayır |
| Host, port ve güvenlik bayrakları | Container App environment variables | Evet, gizli değiller |
| Aynı API anahtarı | Copilot Studio bağlantısı | Hayır |
| MCP URL’si | Copilot Studio “Sunucu URL’si” | Evet, gizli değil |

## 1. Ön koşullar

- Bu değişikliklerin `main` branch’ine birleşmiş olması
- Azure aboneliğinde Contributor veya Owner rolü
- Azure CLI ve GitHub hesabı

PowerShell:

```powershell
az login
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App
az provider register --namespace Microsoft.OperationalInsights
```

Güçlü bir anahtar üretin ve terminal kapanana kadar değişkende tutun:

```powershell
$McpApiKey = python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Anahtarı ekrana, GitHub’a veya `.env` dosyasına kopyalamayın.

## 2. GitHub deposundan ilk dağıtım

```powershell
az containerapp up `
  --name vergi-mcp `
  --resource-group vergi-mcp-rg `
  --location westeurope `
  --repo https://github.com/BrkAzmn/vergiMcp `
  --branch main `
  --ingress external `
  --target-port 8000 `
  --secrets "mcp-api-key=$McpApiKey" `
  --env-vars `
    "VERGI_MCP_API_KEY=secretref:mcp-api-key" `
    "VERGI_MCP_REMOTE_ENABLED=true" `
    "VERGI_MCP_ALLOW_FILE_INPUT=false" `
    "VERGI_MCP_HTTP_HOST=0.0.0.0" `
    "VERGI_MCP_HTTP_PORT=8000"
```

`az containerapp up`, depodaki `Dockerfile` ile imajı üretir ve sonraki `main`
push’larında dağıtım yapan bir GitHub Actions workflow’u oluşturur. Anahtar komut
sırasında Azure Secret olarak kaydedilir; GitHub deposuna veya düz uygulama
değişkenine yazılmaz.

## 3. API anahtarını Azure Secret’a taşıma

```powershell
az containerapp secret set `
  --name vergi-mcp `
  --resource-group vergi-mcp-rg `
  --secrets "mcp-api-key=$McpApiKey"

az containerapp update `
  --name vergi-mcp `
  --resource-group vergi-mcp-rg `
  --set-env-vars `
    "VERGI_MCP_API_KEY=secretref:mcp-api-key" `
    "VERGI_MCP_REMOTE_ENABLED=true" `
    "VERGI_MCP_ALLOW_FILE_INPUT=false" `
    "VERGI_MCP_HTTP_HOST=0.0.0.0" `
    "VERGI_MCP_HTTP_PORT=8000"
```

Portal karşılığı:

1. Container App → **Settings / Secrets** → **Add**.
2. Ad: `mcp-api-key`; değer: ürettiğiniz anahtar.
3. **Application / Containers → Environment variables** bölümünde
   `VERGI_MCP_API_KEY` kaynağını `mcp-api-key` secret reference olarak seçin.

Üretimde tercihen aynı secret’ı Azure Key Vault reference ile yönetin.

## 4. FQDN ve Host allowlist

```powershell
$Fqdn = az containerapp show `
  --name vergi-mcp `
  --resource-group vergi-mcp-rg `
  --query properties.configuration.ingress.fqdn `
  --output tsv

az containerapp update `
  --name vergi-mcp `
  --resource-group vergi-mcp-rg `
  --set-env-vars "VERGI_MCP_ALLOWED_HOSTS=$Fqdn" `
  --min-replicas 1

Write-Host "MCP URL: https://$Fqdn/mcp"
```

Özel alan adı eklerseniz değerleri virgülle ayırın:

```text
VERGI_MCP_ALLOWED_HOSTS=<azure-fqdn>,vergi.example.com
```

`VERGI_MCP_ALLOWED_ORIGINS` sunucudan sunucuya Copilot bağlantısında boş kalabilir.
Tarayıcı tabanlı özel istemci varsa yalnız onun tam HTTPS origin’ini ekleyin.

## 5. Sağlık kontrolü

Container App → **Revisions and replicas → Create new revision → Health probes**
bölümüne startup, liveness ve readiness HTTP probe ekleyin:

```text
Protocol: HTTP
Path: /healthz
Port: 8000
```

Doğrulama:

```powershell
Invoke-RestMethod "https://$Fqdn/healthz"
```

Beklenen yanıt `status: ok` içerir. `/healthz` API anahtarı istemez ve GİB’e ağ
çağrısı yapmaz.

## 6. Copilot Studio bağlantısı

Model Bağlam Protokolü formunda:

```text
Sunucu adı: Vergi MCP
Sunucu açıklaması: GİB mevzuat, vergi takvimi, hesaplama ve UBL-TR kontrolleri
Sunucu URL’si: https://<FQDN>/mcp
Kimlik doğrulaması: API anahtarı
API anahtarı türü: Header
Header adı: X-API-Key
```

Bağlantı oluşturulurken değer olarak `$McpApiKey` içindeki aynı anahtarı girin.
Buraya `mcp-api-key` secret adını değil, secret’ın gerçek değerini yazın.

Power Apps üzerinden manuel custom connector gerekiyorsa
[`deploy/power-platform-mcp.yaml`](../deploy/power-platform-mcp.yaml) dosyasındaki
`host` değerini `$Fqdn` ile değiştirip OpenAPI dosyasını içe aktarın.

## 7. Sorun giderme

- `localhost without on-premise gateway`: URL hâlâ `127.0.0.1`; Azure HTTPS FQDN
  ve sonuna `/mcp` kullanın.
- `401 unauthorized`: Copilot bağlantısındaki anahtar Azure secret ile aynı değil
  veya header adı `X-API-Key` değil.
- `421 Invalid Host header`: `VERGI_MCP_ALLOWED_HOSTS` değeri gerçek FQDN ile aynı
  değil. Şema veya protokol eklemeyin; yalnız host adını yazın.
- Container tekrar başlıyor: API anahtarı 32 karakterden kısa, remote bayrağı kapalı
  veya uzak dağıtımda dosya girdisi açık olabilir. Container loglarını inceleyin.
- GİB aramaları başarısız: Azure outbound ağından `https://gib.gov.tr` erişimini
  kontrol edin.

Anahtar sızarsa yeni bir anahtar üretin, `mcp-api-key` secret’ını güncelleyin, yeni
revision/restart oluşturun ve Copilot bağlantısındaki değeri de değiştirin.
