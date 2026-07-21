# Güvenlik politikası

Güvenlik açığını herkese açık issue içinde fatura, VKN/TCKN, erişim anahtarı veya
mükellef verisi paylaşarak bildirmeyin. Önce hassas verileri tamamen kaldırın ve
proje sahibine özel bir kanal üzerinden yeniden üretim adımlarını iletin.

## Güvenlik modeli

- Varsayılan taşıma yerel `stdio`dur.
- Kimlik doğrulamasız HTTP yalnızca loopback adresine bağlanabilir.
- Yerel dosya erişimi açıkça izin verilen köklerle sınırlandırılır.
- XML DTD ve haricî varlıkları işlenmez; girdi ve satır sayıları sınırlıdır.
- Kullanıcı URL’si yalnızca `https://gib.gov.tr/mevzuat/...` için kabul edilir.
- Fatura verisi dış servislere gönderilmez ve loglanmaz.

Uzak veya çok kullanıcılı dağıtımlar için OAuth 2.1/token doğrulaması, TLS,
kiracı izolasyonu, hız sınırı, güvenli denetim kaydı ve saklama/silme politikaları
eklenmeden üretim verisi kullanmayın.
