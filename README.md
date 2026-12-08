# E-Recete Audit Service

FastAPI servisi: dijital reçeteleri kural tabanlı olarak denetler (zorunlu alanlar, pozitif miktar,
ileri tarih, kalem başı azami adet, mükerrer kalem). Tek reçete, toplu liste ve dosya yükleme
(.json / .csv) ile denetim desteklenir.

## Mimari

Bağımlılıklar içe doğru akar: `api -> application -> core`. `infrastructure`, `core` içinde
tanımlı arayüzleri (port) gerçekler; `core` dış katmanlara bağımlı değildir.

| Katman | Konum | İçerik |
|---|---|---|
| core | `app/core` | `Prescription`, `PrescriptionItem`, `RuleDefinition`, `AuditFinding`, `AuditReport`, `RuleEngine`, `RuleProviderPort`, `SutRuleProviderPort`, `PrescriptionParserPort`, `SutServiceError` |
| application | `app/application` | `AuditPrescriptionUseCase`, `BatchAuditUseCase`, `UploadAuditUseCase`, `BatchAuditSummary` |
| infrastructure | `app/infrastructure` | `JsonPrescriptionReader`, `CsvPrescriptionReader`, `JsonFileRuleProvider`, `MockRuleProvider`, `HttpSutRuleProvider`, `MockSutRuleProvider` |
| api | `app/api` | FastAPI router'ları, Pydantic şemaları, bağımlılık kablolaması |

Adaptörler değiştirilebilirdir; ileride Medula/harici web servisi adaptörleri eklenebilir.

## Kurulum ve çalıştırma

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -e ".[test]"
cp .env.example .env              # Windows: copy .env.example .env
uvicorn app.main:app --reload
```

Etkileşimli dokümantasyon: http://127.0.0.1:8000/docs

## Yapılandırma (`.env`)

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `APP_ENV` | `development` | Ortam etiketi |
| `RULE_PROVIDER` | `json` | `json` veya `mock` |
| `RULES_FILE` | `data/sample_rules.json` | `json` sağlayıcısı için kural dosyası |
| `SUT_SERVICE_ENABLED` | `false` | SUT servis kurallarını denetime dahil eder |
| `SUT_SERVICE_PROVIDER` | `http` | `http` (gerçek servis) veya `mock` (geliştirme/test için örnek SUT kuralı) |
| `SUT_SERVICE_URL` | _(boş)_ | `http` için zorunlu; http(s) adresi |
| `SUT_SERVICE_TIMEOUT` | `5` | İstek zaman aşımı (saniye) |
| `SUT_SERVICE_CACHE_TTL` | `300` | Başarılı SUT kural yanıtlarının bellekte tutulma süresi (sn); `0` kapatır |
| `SUT_SERVICE_FAIL_OPEN` | `false` | SUT erişilemezse 503 yerine yerel kurallarla devam eder |

`.env` commit edilmez; yalnızca `.env.example` takip edilir.

## Uç noktalar

| Metot | Yol | Açıklama |
|---|---|---|
| GET | `/health` | Sağlık kontrolü, `{"status": "ok"}` |
| POST | `/v1/prescriptions/check` | Tek reçeteyi denetler (JSON gövde) |
| POST | `/v1/prescriptions/batch-check` | Reçete listesini denetler: `{"prescriptions": [...]}` (en az 1 reçete) |
| POST | `/v1/prescriptions/upload` | `.json` veya `.csv` dosyasını yükler, özet rapor döner |

Reçete gövdesi:

```json
{
  "prescription_id": "rx-1",
  "patient_id": "p-1",
  "prescribed_at": "2026-06-01",
  "items": [{"item_code": "A", "item_name": "Aspirin", "quantity": 2, "dosage": "1x1"}]
}
```

### Dosya yükleme (`/v1/prescriptions/upload`)

`multipart/form-data`, alan adı `file`:

```bash
curl -F "file=@reçeteler.csv" http://127.0.0.1:8000/v1/prescriptions/upload
```

Kurallar:

- Uzantı `.json` veya `.csv` olmalıdır (büyük/küçük harf fark etmez); aksi halde **400**.
- Boyut sınırı 5 MB; aşılırsa **413**.
- Dosya bozuksa (geçersiz JSON/CSV, boş dosya, eksik alan, hatalı tarih veya miktar, UTF-8 olmayan içerik) **422**. Hata mesajları hasta/reçete verisi içermez.
- **JSON:** tek reçete nesnesi veya reçete nesnelerinin listesi; yapı yukarıdaki gövdeyle aynıdır.
- **CSV:** UTF-8 (BOM olabilir), başlık satırı zorunlu. Sütunlar:
  `prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage`
  (`item_code` ve `dosage` boş olabilir). Aynı `prescription_id`'ye sahip satırlar tek reçetenin
  kalemleri olarak gruplanır; hasta ve tarih bu satırlarda aynı olmalıdır. Tarih `YYYY-MM-DD`.

Yanıt:

```json
{
  "total_prescriptions": 3,
  "passed_prescriptions": 2,
  "error_prescriptions": 1,
  "warning_prescriptions": 1,
  "prescriptions": [
    {"prescription_id": "rx-err", "passed": false,
     "findings": [{"rule_id": "max-item-quantity", "severity": "error", "message": "...",
                   "field": "quantity", "item_code": "A"}]}
  ]
}
```

`passed_prescriptions`: `error` bulgusu olmayan reçeteler (uyarılar reçeteyi başarısız yapmaz).
`error_prescriptions` / `warning_prescriptions`: ilgili seviyede en az bir bulgusu olan reçeteler;
bir reçete her ikisinde de sayılabilir.

## Kurallar

`data/sample_rules.json` içindeki kurallar: zorunlu alanlar, `quantity > 0`, reçete tarihi
bugünden ileri olamaz (`not_in_future`), kalem başı azami adet `quantity <= 20`, aynı ilaç kodunun
tekrarı (`unique_by`, `warning`). Operatörler: `eq, ne, gt, gte, lt, lte, in, not_in, exists,
not_in_future, unique_by`.

## SUT servis entegrasyonu

`SUT_SERVICE_ENABLED=true` iken tekil (`/check`), toplu (`/batch-check`) ve yükleme (`/upload`)
akışları yerel kurallara ek olarak SUT kurallarını da uygular. Servis yalnızca **kural tanımlarını**
döndürür (`GET SUT_SERVICE_URL`); kurallar yerelde değerlendirilir, **hasta/reçete verisi servise
gönderilmez**.

Beklenen yanıt: kural dizisi veya `{"rules": [...]}`. Her kural, yerel kural dosyasıyla aynı
alanlara sahiptir: `rule_id, description, target, field, operator, expected, severity, message`.
Dönüşümde kurallara `source="sut"` atanır (yerel kurallar `"local"`); yanıtlardaki her bulguda
`source` alanı yer alır. Bilinmeyen `target`/`operator` veya eksik alan içeren yanıt geçersiz sayılır.

Hata yönetimi: servis erişilemez, zaman aşımına uğrar, HTTP hatası verir veya geçersiz yanıt
dönerse denetim uç noktaları **503** döner (`SUT service is unavailable...`). SUT kontrolleri
atlanarak reçetelerin "geçmiş" görünmesi bilerek engellenmiştir. `SUT_SERVICE_FAIL_OPEN=true` ise 503 yerine denetim yalnızca yerel kurallarla sürer ve her
rapora `sut-service-unavailable` (`warning`, `source="sut"`) bulgusu eklenir; böylece SUT
kontrollerinin yapılmadığı görünür kalır (uyarı reçeteyi başarısız saymaz, ancak sonuç eksiktir).
Hata mesajları ve loglar yalnızca
genel bilgi içerir (URL, yanıt gövdesi veya reçete verisi yazılmaz).

Önbellek: `http` sağlayıcısında başarılı yanıtlar `SUT_SERVICE_CACHE_TTL` saniye boyunca süreç
belleğinde tutulur (süreç başına; çoklu worker'da her biri kendi önbelleğine sahiptir). Hatalar
önbelleğe alınmaz ve süresi dolan kurallar servis erişilemezken kullanılmaz; kesinti hemen görünür,
düzelme sonraki istekte yakalanır. Kuralları anında yenilemek için TTL'i düşürün veya uygulamayı
yeniden başlatın.

Geliştirme için `SUT_SERVICE_PROVIDER=mock` ile dış servis olmadan örnek bir SUT kuralı
(`sut-dosage-required`, uyarı) kullanılabilir.

## Gizlilik

Hasta ve reçete verisi loglara yazılmaz; yükleme hatalarında bu veriyi içeren ayrıntılar
istemciye de döndürülmez. Gizli bilgiler `.env` ile yönetilir, depoya eklenmez.

## Testler

```bash
python -m pytest
```
