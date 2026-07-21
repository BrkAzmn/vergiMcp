# Güvenlik politikası

Güvenlik açığını herkese açık issue içinde fatura, VKN/TCKN, erişim anahtarı veya
mükellef verisi paylaşarak bildirmeyin. Önce hassas verileri tamamen kaldırın ve
proje sahibine özel bir kanal üzerinden yeniden üretim adımlarını iletin.

## Güvenlik modeli

- Varsayılan taşıma yerel `stdio`dur.
- Kimlik doğrulamasız HTTP yalnızca loopback adresine bağlanabilir.
- Uzak HTTP; açık remote onayı, en az 32 karakter API anahtarı ve kapalı dosya yolu
  erişimi olmadan başlamaz.
- API anahtarı `X-API-Key` veya `Authorization: Bearer` üzerinden sabit zamanlı
  karşılaştırmayla doğrulanır ve loglanmaz.
- Yerel dosya erişimi açıkça izin verilen köklerle sınırlandırılır.
- XML DTD ve haricî varlıkları işlenmez; girdi ve satır sayıları sınırlıdır.
- Kullanıcı URL’si yalnızca `https://gib.gov.tr/mevzuat/...` için kabul edilir.
- Fatura verisi dış servislere gönderilmez ve loglanmaz.

Azure dağıtımında API anahtarını Container Apps Secret veya Key Vault reference
olarak saklayın; düz ortam değişkeni, `.env`, issue veya log içine yazmayın. Azure
ingress TLS sağlamalı, `VERGI_MCP_ALLOWED_HOSTS` gerçek FQDN ile sınırlandırılmalı ve
`VERGI_MCP_ALLOW_FILE_INPUT=false` kalmalıdır. Çok kiracılı veya kullanıcı bazlı yetki
gereken senaryolarda statik API anahtarı yerine OAuth 2.1/Entra ID, hız sınırı,
denetim kaydı ve saklama/silme politikaları uygulanmalıdır.
