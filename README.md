# E-Recete Audit Service

FastAPI servisi: dijital reçeteleri kural tabanlı olarak denetler (zorunlu alanlar, pozitif miktar,
ileri tarih, kalem başı azami adet, mükerrer kalem). Tek reçete, toplu liste ve dosya yükleme
(.json / .csv) ile denetim desteklenir.

## Mimari

Bağımlılıklar içe doğru akar: `api -> application -> core`. `infrastructure`, `core` içinde
tanımlı arayüzleri (port) gerçekler; `core` dış katmanlara bağımlı değildir.

| Katman | Konum | İçerik |
|---|---|---|
| core | `app/core` | `Prescription`, `PrescriptionItem`, `RuleDefinition`, `AuditFinding`, `AuditReport`, `RuleEngine`, `RuleProviderPort`, `PrescriptionParserPort` |
| application | `app/application` | `AuditPrescriptionUseCase`, `BatchAuditUseCase`, `UploadAuditUseCase`, `BatchAuditSummary` |
| infrastructure | `app/infrastructure` | `JsonPrescriptionReader`, `CsvPrescriptionReader`, `JsonFileRuleProvider`, `MockRuleProvider` |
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

## Gizlilik

Hasta ve reçete verisi loglara yazılmaz; yükleme hatalarında bu veriyi içeren ayrıntılar
istemciye de döndürülmez. Gizli bilgiler `.env` ile yönetilir, depoya eklenmez.

## Testler

```bash
python -m pytest
```
