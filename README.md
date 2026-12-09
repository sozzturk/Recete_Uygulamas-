# E-Recete Audit Service

FastAPI servisi: dijital reçeteleri kural tabanlı olarak denetler (zorunlu alanlar, pozitif miktar,
ileri tarih, kalem başı azami adet, mükerrer kalem). Tek reçete, toplu liste ve dosya yükleme
(.json / .csv) ile denetim desteklenir.

## Mimari

Bağımlılıklar içe doğru akar: `api -> application -> core`. `infrastructure`, `core` içinde
tanımlı arayüzleri (port) gerçekler; `core` dış katmanlara bağımlı değildir.

| Katman | Konum | İçerik |
|---|---|---|
| core | `app/core` | `Prescription`, `PrescriptionItem`, `RuleDefinition`, `AuditFinding`, `AuditReport`, `RuleEngine`, `RuleProviderPort`, `RuleRepositoryPort`, `SutRuleProviderPort`, `PrescriptionParserPort`, `AuditRepositoryPort`, `AuditSessionSummary/Detail`, `SutServiceError`, `AuditStorageError` |
| application | `app/application` | `AuditPrescriptionUseCase`, `BatchAuditUseCase`, `UploadAuditUseCase`, `AuditHistoryUseCase`, `SeedDefaultRulesUseCase`, `BatchAuditSummary` |
| infrastructure | `app/infrastructure` | `JsonPrescriptionReader`, `CsvPrescriptionReader`, `ExportPrescriptionReader`, `JsonFileRuleProvider`, `MockRuleProvider`, `HttpSutRuleProvider`, `MockSutRuleProvider`, `SqlAlchemyAuditRepository`, `SqlAlchemyRuleRepository` (SQLAlchemy) |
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
Eczacı web arayüzü: http://127.0.0.1:8000/ui (bkz. [Web arayüzü](#web-arayüzü))

## Web arayüzü

Sunucu çalışırken tarayıcıdan **http://127.0.0.1:8000/ui** adresini açın (`/` adresi buraya
yönlendirir). Ek kurulum veya frontend framework'ü gerekmez; sayfa `app/api/ui/` altındaki
düz HTML/CSS/JS dosyalarından FastAPI tarafından sunulur ve mevcut API uç noktalarını aynen kullanır.

Kullanım:

1. **Dosya yükle:** önce *Dosya biçimi*ni seçin (Standart: `.json`/`.csv`; Dışa aktarma dosyası: `.csv`/`.txt`/`.tsv`), sonra dosyayı (en fazla 5 MB) seçip **Denetle**'ye basın. Dosya
   `POST /v1/prescriptions/upload` ile gönderilir. Biçimler için [Dosya yükleme](#dosya-yükleme-v1prescriptionsupload) bölümüne bakın.
2. **Özet kartları:** toplam reçete, hatasız (error bulgusu olmayan), error içeren ve warning içeren
   reçete sayıları.
3. **Filtreleme:** *Önem* (Error, Warning) ve *Kaynak* (SUT servisi = `sut_service`, Yerel = `local`)
   düğmeleriyle bulgular süzülür. Her grupta birden fazla seçenek açılabilir (grup içinde "veya",
   gruplar arasında "ve"); örneğin Error + SUT servisi yalnızca SUT servisinden gelen error bulgularını
   gösterir. **Tümü** o grubun filtresini temizler; iki grup da "Tümü" iken bulgusu olmayan reçeteler
   dahil hepsi listelenir. Reçeteye tıklayınca bulguları (kural, mesaj, kalem kodu, kaynak) açılır.
4. **Geçmiş Denetimler:** sayfanın üstünde önceki denetimler (kaynak, tarih ve sayaçlarla) listelenir;
   birine tıklayınca özet kartları, filtreler ve bulgular o denetim için yüklenir. Her yüklemeden sonra liste
   kendiliğinden yenilenir (**Yenile** düğmesi de vardır). Kayıt servisi kapalıysa listede bir uyarı gösterilir,
   yükleme ve filtreleme çalışmaya devam eder.
5. **Hatalar:** desteklenmeyen uzantı (400), 5 MB üstü dosya (413), okunamayan/bozuk dosya (422) ve
   SUT servisine ulaşılamaması (503) ekranda açıklayıcı mesajla gösterilir.

Gizlilik: arayüz reçete/hasta verisini yalnızca bellekte tutar (geçmiş verisi sunucudan okunur ve
yalnızca ekranda gösterilir); konsola, `localStorage`/`sessionStorage`'a
veya çerezlere yazmaz, veriyi DOM'a `textContent` ile ekler (HTML enjeksiyonu yok). Sayfa
`Cache-Control: no-store` ve yalnızca aynı kaynağa izin veren bir `Content-Security-Policy` ile gelir.
Bu kurallar testlerle korunur (`tests/test_ui.py`).

## Yapılandırma (`.env`)

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `APP_ENV` | `development` | Ortam etiketi |
| `DATABASE_URL` | `sqlite:///./data/audit.db` | Denetim geçmişi veritabanı (SQLAlchemy URL); boş değer geçmişi kapatır |
| `RULE_PROVIDER` | `db` | `db` (veritabanındaki kurallar), `json` (dosyadan) veya `mock` |
| `RULES_FILE` | `data/sample_rules.json` | Varsayılan kurallar: `db` için tohum kaynağı, `json` için canlı kaynak |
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
| GET | `/ui` | Eczacı web arayüzü (`/` buraya yönlendirir; OpenAPI'de listelenmez) |
| POST | `/v1/prescriptions/check` | Tek reçeteyi denetler (JSON gövde) |
| POST | `/v1/prescriptions/batch-check` | Reçete listesini denetler: `{"prescriptions": [...]}` (en az 1 reçete) |
| GET | `/v1/audits` | Geçmiş denetim oturumları (yeniden eskiye; `limit` 1-200, `offset`) |
| GET | `/v1/audits/{audit_id}` | Seçilen denetimin reçete ve bulgu detayı (yoksa 404) |
| POST | `/v1/prescriptions/upload` | `.json`/`.csv` (standart) veya dışa aktarma dosyası (`?format=export`) yükler, özet rapor döner |

Reçete gövdesi:

```json
{
  "prescription_id": "rx-1",
  "patient_id": "p-1",
  "prescribed_at": "2026-06-01",
  "items": [{"item_code": "A", "item_name": "Aspirin", "quantity": 2, "dosage": "1x1"}]
}
```

**Opsiyonel alanlar** (yoksa varsayılan değerlerle eski akış aynen çalışır):

| Alan | Seviye | Varsayılan | Açıklama |
|---|---|---|---|
| `diagnosis_codes` | reçete | `[]` | Teşhis (ICD) kodları, ör. `["E11.9", "I10"]` |
| `report_code` | reçete | `null` | Rapor kodu; verilirse `has_report` otomatik `true` olur |
| `has_report` | reçete | `false` | Rapor var mı (kod olmadan da verilebilir) |
| `daily_dose` | kalem | `null` | Günlük doz (birim/gün) |
| `usage_days` | kalem | `null` | Kullanım süresi (gün, `>= 0`) |

Kalemde türetilen `total_dose` = `daily_dose x usage_days` (biri yoksa `null`) kurallarda kullanılabilir.

### Dosya yükleme (`/v1/prescriptions/upload`)

`multipart/form-data`, alan adı `file`:

```bash
curl -F "file=@reçeteler.csv" http://127.0.0.1:8000/v1/prescriptions/upload
```

`format` sorgu parametresi dosya biçimini seçer: `standard` (varsayılan, aşağıdaki kurallar) veya
`export` (bkz. [Dışa aktarma dosyaları](#dışa-aktarma-dosyaları)). Geçersiz değer **422** döner.

```bash
curl -F "file=@data/sample_export.csv" "http://127.0.0.1:8000/v1/prescriptions/upload?format=export"
```

Kurallar (`standard` biçimi):

- Uzantı `.json` veya `.csv` olmalıdır (büyük/küçük harf fark etmez); aksi halde **400**.
- Boyut sınırı 5 MB; aşılırsa **413**.
- Dosya bozuksa (geçersiz JSON/CSV, boş dosya, eksik alan, hatalı tarih veya miktar, UTF-8 olmayan içerik) **422**. Hata mesajları hasta/reçete verisi içermez.
- **JSON:** tek reçete nesnesi veya reçete nesnelerinin listesi; yapı yukarıdaki gövdeyle aynıdır.
- **CSV:** UTF-8 (BOM olabilir), başlık satırı zorunlu. Sütunlar:
  `prescription_id,patient_id,prescribed_at,item_code,item_name,quantity,dosage`
  (`item_code` ve `dosage` boş olabilir). Opsiyonel sütunlar: `daily_dose`, `usage_days`,
  `diagnosis_codes` (`;` ile ayrılmış, ör. `E11.9;I10`), `report_code`, `has_report`
  (`true/1/evet`); ondalık için `,` veya `.` kabul edilir. Reçete düzeyindeki sütunlar
  (`diagnosis_codes`, `report_code`, `has_report`) aynı reçetenin satırlarında aynı olmalıdır. Aynı `prescription_id`'ye sahip satırlar tek reçetenin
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
                   "field": "quantity", "item_code": "A", "source": "local"}]}
  ]
}
```

`passed_prescriptions`: `error` bulgusu olmayan reçeteler (uyarılar reçeteyi başarısız yapmaz).
`error_prescriptions` / `warning_prescriptions`: ilgili seviyede en az bir bulgusu olan reçeteler;
bir reçete her ikisinde de sayılabilir.

### Dışa aktarma dosyaları

`?format=export` (arayüzde *Dosya biçimi → Dışa aktarma dosyası*), eczane otomasyonu/Medula
tarzı dışa aktarmalardaki özel sütun yapısını okur (`ExportPrescriptionReader`,
`app/infrastructure/export_reader.py`). Standart biçimin sütun adlarını da anlar. Uzantılar: `.csv`, `.txt`, `.tsv`.
Örnek: [data/sample_export.csv](data/sample_export.csv) (tarihleri üretildiği güne göredir; ileride
geçerlilik kuralları nedeniyle farklı bulgular çıkabilir).

- **Biçim:** ayırıcı otomatik bulunur (`;` `,` sekme `|`); kodlama UTF-8 (BOM olabilir) veya Windows-1254;
  boş satırlar atlanır; tırnaklı alanlar desteklenir.
- **Sütun eşleme:** başlıklar büyük/küçük harf, Türkçe karakter ve noktalamadan bağımsız eşleşir
  (`Kullanım Süresi (Gün)` = `kullanim_suresi_gun`).

| Alan | Kabul edilen başlıklar (örnekler) | Zorunlu |
|---|---|---|
| Reçete no | `Reçete No`, `Reçete Numarası`, `prescription_id` | evet |
| Düzenlenme tarihi | `Düzenlenme Tarihi`, `Reçete Tarihi`, `Tarih` | evet |
| Adet | `Adet`, `Kutu`, `Miktar`, `quantity` | evet |
| İlaç kodu / adı | `İlaç Kodu`, `Barkod` / `İlaç Adı`, `Ürün Adı` | en az biri |
| Hasta no | `Hasta No`, `Hasta Kodu` | hayır (boş = `""`, kural yakalar) |
| ICD | `ICD`, `ICD Kodu`, `Tanı Kodu`, `Teşhis` | hayır |
| Rapor | `Rapor No`, `Rapor`, `Rapor Var Mı` | hayır |
| Doz / günlük doz | `Doz` (metin, ör. `1x2`) / `Günlük Doz` | hayır |
| Kullanım süresi | `Kullanım Süresi (Gün)`, `Tedavi Süresi`, `Gün` | hayır |

  Başka başlıklar için `ExportPrescriptionReader(column_map={"prescription_id": ["Protokol"]})`
  ile eşleme eklenebilir.
- **Normalizasyon:** tarihler `gg.aa.yyyy`, `gg/aa/yyyy`, `yyyy-aa-gg`, `yyyyaagg` (saat eki olabilir);
  sayılarda ondalık virgül ve binlik ayırıcı (`1.234,5`); ICD kodları `;` `,` `|` `/` veya boşlukla
  ayrılır, büyük harfe çevrilir, tekrarlar atılır; kullanım süresi `10`, `10 gün`, `2 hafta` (14), `1 ay` (30);
  rapor hücresi `Evet/Hayır/Var/Yok` ise bayrak (`has_report`), aksi halde rapor kodudur (sayısal `1`/`0`
  değerleri bayrak sayılır); `Günlük Doz` boşsa ve `Doz` `NxM` biçimindeyse `N*M` kullanılır.
- **Çok satırlı reçete:** aynı reçete no'lu satırlar tek reçetenin kalemleridir; hasta, tarih, ICD ve rapor
  yalnızca ilk satırda dolu olabilir. Aynı reçetede çelişen değerler (farklı hasta/tarih/rapor) hata verir.
- **Güvenli varsayılanlar:** boş adet `0` olur (`positive-quantity` kuralı yakalar), boş ilaç adı ilaç kodunu
  kullanır, eksik opsiyonel alanlar boş/`None` kalır.
- **Bozuk veri:** zorunlu sütun eksikliği, okunamayan tarih/sayı/süre, boş dosya ve çözülemeyen kodlama
  **422** döner. Hata mesajları yalnızca satır numarası ve alan adı içerir; hücre değerleri (hasta/reçete
  verisi) mesajlara ve loglara yazılmaz.

## Denetim geçmişi (veritabanı)

Tekil (`/check`), toplu (`/batch-check`) ve yükleme (`/upload`) denetimlerinin sonuçları
SQLAlchemy ile `DATABASE_URL` adresindeki veritabanına kaydedilir. Varsayılan yerel SQLite
dosyasıdır (`./data/audit.db`, Git'e eklenmez: `*.db`, `*.sqlite3` `.gitignore`'dadır; klasör ve
tablolar ilk kullanımda otomatik oluşturulur). PostgreSQL uyumlu şema kullanılır:

```
DATABASE_URL=postgresql+psycopg://kullanici:sifre@localhost:5432/erecete   # pip install "psycopg[binary]"
```

Şema sürüm yönetimi (migration) yoktur; tablolar `create_all` ile oluşturulur, şema değişirse
yeni bir veritabanı kullanın veya Alembic ekleyin.

- **Ne saklanır:** oturum (kimlik, zaman, kaynak: `single`/`batch`/`upload`, yükleme biçimi: `standard`/`export`),
  sayaçlar, reçete numarası ve bulgular (kural, önem, `local`/`sut_service` kaynağı, mesaj, alan, ilaç kodu).
- **Ne saklanmaz:** hasta T.C. kimlik no, ad-soyad, telefon, hasta no, ilaç adı ve yüklenen dosyanın adı.
  Modellerde ve tablolarda bu alanlar yoktur; test, tablo sütunlarını izin listesiyle sınar, bu yüzden
  yeni bir sütun eklemek testi bilinçli olarak bozar.
- **Hata davranışı:** kayıt başarısız olursa (veritabanı kapalı vb.) denetim yine normal sonucunu döner;
  yalnızca genel bir uyarı loglanır (veri içermez) ve `audit_id` `null` olur. Geçmiş uç noktaları
  veritabanı kapalı/devre dışıysa **503** döner. Geçersiz `DATABASE_URL` uygulamayı başlatırken/ilk
  istekte hata verir (URL hata mesajında gösterilmez).
- **Denetim kimliği:** `/upload` ve `/batch-check` yanıtında `audit_id`, `/check` yanıtında `X-Audit-Id`
  başlığı olarak döner.

`GET /v1/audits` yanıtı: `{"audits": [{"audit_id", "created_at", "source", "file_format",
"total_prescriptions", "passed_prescriptions", "error_prescriptions", "warning_prescriptions"}], "limit", "offset"}`.
`GET /v1/audits/{audit_id}` aynı alanlara ek olarak `prescriptions` (reçete + bulgular) döner; biçimi `/upload`
yanıtıyla aynıdır.

## Kural tanımları (veritabanı)

Varsayılan olarak (`RULE_PROVIDER=db`) yerel kurallar `DATABASE_URL` veritabanındaki `rules` tablosundan
okunur; denetim geçmişiyle aynı bağlantıyı kullanır. SUT servisi kuralları ise her zaman servisten gelir ve
veritabanına yazılmaz (`source="sut_service"`; depo yalnızca `local` kural kabul eder).

- **Tohumlama (seed):** uygulama açılırken (ve ilk istekte) `RULES_FILE` içindeki kurallar `SeedDefaultRulesUseCase`
  ile veritabanına eklenir. Yalnızca **veritabanında olmayan** `rule_id`'ler eklenir; veritabanında düzenlenmiş
  veya kapatılmış kurallar yeniden başlatmada ezilmez. Aynı veritabanına birden çok süreç aynı anda tohum
  yazsa bile tekrar kayıt oluşmaz. Dosyaya sonradan eklenen yeni kurallar bir sonraki açılışta eklenir;
  var olan bir kuralın dosyadaki değişikliği ise veritabanına yansımaz (veritabanı kazanır).
- **Kural kapatma:** bir kuralı silmek yerine `enabled=false` yapın. Silinen bir varsayılan kural bir sonraki
  açılışta yeniden tohumlanır. Kapalı kurallar denetimde çalıştırılmaz.
- **Port:** `RuleRepositoryPort`, `RuleProviderPort` ile uyumludur (`get_rules()` = açık kurallar, değerlendirme
  sırasıyla) ve yönetim işlemlerini ekler: `list_rules`, `get_rule`, `upsert_rule`, `set_enabled`, `delete_rule`,
  `seed_missing`. Kurallar kaydedilirken doğrulanır (hedef, operatör, önem `error`/`warning`, parametreler).
  Yönetim işlemleri için şimdilik HTTP uç noktası yoktur (kimlik doğrulama olmadan kural düzenletmemek için);
  kurallar veritabanında veya depo sınıfı üzerinden değiştirilir:

  ```python
  repo.set_enabled("positive-quantity", False)
  repo.upsert_rule(RuleDefinition(rule_id="max-item-quantity", ..., operator="lte", expected=5, ...))
  ```
- **Hata davranışı:** veritabanı yapılandırılmış ama erişilemiyorsa denetim uç noktaları **503** döner
  (`Rule store is unavailable...`); kural kümesi olmadan denetimin "geçmiş" görünmesi bilerek engellenmiştir.
  `DATABASE_URL` boşsa `db` sağlayıcısı doğrudan `RULES_FILE` dosyasını okur. `RULE_PROVIDER=json` her istekte
  dosyayı okumaya devam eder.
- **Gizlilik:** `rules` tablosu yalnızca kural tanımı içerir (hasta veya reçete verisi yok).

## Kurallar

`data/sample_rules.json` içindeki kurallar: zorunlu alanlar, `quantity > 0`, reçete tarihi
bugünden ileri olamaz (`not_in_future`), kalem başı azami adet `quantity <= 20`, aynı ilaç kodunun
tekrarı (`unique_by`, `warning`). Operatörler: `eq, ne, gt, gte, lt, lte, in, not_in, exists,
not_in_future, unique_by, max_age_days, any_prefix_in, lte_if_present`.

### Kural kapsamı ve yeni operatörler

- `item_codes` (opsiyonel): kuralı belirli ilaç/kalem kodlarına sınırlar. `item` kurallarında yalnızca
  bu kodlu kalemlere uygulanır; `prescription` kurallarında reçetede bu kodlardan en az biri
  varsa tetiklenir.
- `max_age_days`: tarih alanı en çok `expected` gün önce olmalı (geçerlilik süresi; ileri tarih
  burada hata sayılmaz, bunu `not_in_future` yakalar).
- `any_prefix_in`: koleksiyon alanındaki (ör. `diagnosis_codes`) en az bir değer `expected`
  öneklerinden biriyle başlamalı (büyük/küçük harf ve boşluk duyarsız; `E11` -> `E11.9` eşleşir).
- `lte_if_present`: `lte` gibi, ancak değer yoksa geçer (eksik değeri `exists` kuralıyla ayrıca zorlayın).
- `exists`: boş koleksiyon (`[]`) "yok" sayılır.

## SUT servis entegrasyonu

`SUT_SERVICE_ENABLED=true` iken tekil (`/check`), toplu (`/batch-check`) ve yükleme (`/upload`)
akışları yerel kurallara ek olarak SUT kurallarını da uygular. Servis yalnızca **kural tanımlarını**
döndürür (`GET SUT_SERVICE_URL`); kurallar yerelde değerlendirilir, **hasta/reçete verisi servise
gönderilmez**.

Beklenen yanıt: kural dizisi veya `{"rules": [...]}`. Her kural, yerel kural dosyasıyla aynı
alanlara sahiptir: `rule_id, description, target, field, operator, expected, severity, message`.
Dönüşümde kurallara `source="sut_service"` atanır (yerel kurallar `"local"`); yanıtlardaki her bulguda
`source` alanı bu değerlerden biriyle yer alır. Servisin gönderdiği `source` alanı yok sayılır, yani
uzak bir kural kendini yerel kural gibi gösteremez. Kurallar isteğe bağlı `item_codes` ile
kapsamlanabilir. Bilinmeyen `target`/`operator` veya eksik alan içeren yanıt geçersiz sayılır.

Hata yönetimi: servis erişilemez, zaman aşımına uğrar, HTTP hatası verir veya geçersiz yanıt
dönerse denetim uç noktaları **503** döner (`SUT service is unavailable...`). SUT kontrolleri
atlanarak reçetelerin "geçmiş" görünmesi bilerek engellenmiştir. `SUT_SERVICE_FAIL_OPEN=true` ise 503 yerine denetim yalnızca yerel kurallarla sürer ve her
rapora `sut-service-unavailable` (`warning`, `source="sut_service"`) bulgusu eklenir; böylece SUT
kontrollerinin yapılmadığı görünür kalır (uyarı reçeteyi başarısız saymaz, ancak sonuç eksiktir).
Hata mesajları ve loglar yalnızca
genel bilgi içerir (URL, yanıt gövdesi veya reçete verisi yazılmaz).

Önbellek: `http` sağlayıcısında başarılı yanıtlar `SUT_SERVICE_CACHE_TTL` saniye boyunca süreç
belleğinde tutulur (süreç başına; çoklu worker'da her biri kendi önbelleğine sahiptir). Hatalar
önbelleğe alınmaz ve süresi dolan kurallar servis erişilemezken kullanılmaz; kesinti hemen görünür,
düzelme sonraki istekte yakalanır. Kuralları anında yenilemek için TTL'i düşürün veya uygulamayı
yeniden başlatın.

Geliştirme için `SUT_SERVICE_PROVIDER=mock` ile dış servis olmadan
[data/sample_sut_rules.json](data/sample_sut_rules.json) dosyasındaki örnek SUT kuralları kullanılır
(servis yanıt biçimiyle aynıdır; kod ve eşik değerleri **örnek amaçlıdır**, gerçek SUT limitleri değildir):

| Senaryo | Kural(lar) | Örnek |
|---|---|---|
| Rapor / ICD zorunluluğu | `sut-report-required-insulin`, `sut-icd-required-insulin` | `INS-001` kalemi varsa `has_report` true ve ICD `E10-E14` önekli olmalı |
| Geçerlilik süresi | `sut-validity-antibiotic`, `sut-validity-general` | `ABX-001` için 4 gün, genel 30 gün (`prescribed_at` + `max_age_days`) |
| Tedavi süresi / kutu / doz | `sut-usage-days-required-antibiotic`, `sut-max-usage-days-antibiotic`, `sut-box-limit-antibiotic`, `sut-max-daily-dose-analgesic`, `sut-max-total-dose-analgesic` | `ABX-001`: kullanım süresi zorunlu, en çok 14 gün, en çok 2 kutu; `PAIN-001`: günlük doz <= 6, toplam doz <= 60 |
| Genel | `sut-dosage-required` | Her kalemde doz bilgisi (uyarı) |

## Gizlilik

Hasta ve reçete verisi loglara yazılmaz; yükleme hatalarında bu veriyi içeren ayrıntılar
istemciye de döndürülmez. Gizli bilgiler `.env` ile yönetilir, depoya eklenmez.

## Testler

```bash
python -m pytest
```

Arayüzdeki filtre mantığı testleri Node.js varsa çalışır, yoksa atlanır.
