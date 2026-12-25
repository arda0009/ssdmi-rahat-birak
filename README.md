# SSD'mi Rahat Bırak

![SSD'mi Rahat Bırak Kapak](assets/cover.png)

Bilgisayarda `"C diski neden doldu?"` sorusuna klasik ağaç listelerinden daha anlaşılır bir cevap veren hafif Windows masaüstü aracı.

Klasik disk analiz programları binlerce klasör ve megabayt değeri gösterir ama kullanıcıya *"Ben bu klasörü silsem sistem bozulur mu, yoksa sadece birikmiş önbellek mi?"* sorusunun cevabını vermez. **SSD'mi Rahat Bırak**, diskteki büyük dosya ve klasörleri sıralamanın yanında neyin önbellek, neyin proje kalıntısı (`node_modules`, `.venv`), neyin unutulmuş `.iso`/video ve neyin dokunulmaması gereken sistem dosyası olduğunu görsel olarak ayırır.

---

## Ne Yapıyor?

- **Hızlı Paralel Tarama:** Python `os.scandir` ve çoklu iş parçacığı (`4–12` worker) ile çalışır. Windows junction/symlink döngülerine takılmaz, erişim izni olmayan sistem klasörlerini sessizce sayıp atlar. Varsayılan **Hızlı Mod**, on binlerce hardlink barındıran `WinSxS` gibi klasörleri es geçerek saniyeler içinde sonuç verir; istenirse **Tam Mod** seçilebilir.
- **Görsel Özet & Etkileşimli Treemap:** Kategorilere göre interaktif halka (donut) grafik ve kutulara tıklayarak alt klasörlere inebileceğin Treemap haritası.
- **Geliştirici & Önbellek Avcısı:** Eski projelerde unutulmuş `node_modules`, `.venv`, `__pycache__`, `.gradle`, `Temp`, `ShaderCache` gibi klasörleri ayrı bir sekmede toplar.
- **3 Aşamalı Kopya Bulucu (5 MB+):** Tüm diski hashleyip vakit kaybetmek yerine önce dosya boyutuna, sonra ilk/son 64 KB `blake2b` özetine, yalnızca eşleşenlerde tam dosyaya bakar.
- **Zamanla Büyüme Farkı (SQLite):** Her taramanın özetini yerel bir SQLite veritabanına yazar. Bir sonraki taramada hangi klasörün `+X GB` büyüdüğünü doğrudan gösterir.
- **Güvenli Silme:** `C:\Windows` ve sistem çekirdek yolları kod seviyesinde kilitlidir. Sildiğin her dosya/klasör kalıcı olarak yok edilmez; Windows **Geri Dönüşüm Kutusu**'na taşınır.

---

## İndir & Çalıştır

### 1. Hazır `.exe` (Kurulumsuz)
[Releases](../../releases) sayfasından `SSDmiRahatBirak.exe` dosyasını indirip doğrudan çalıştırabilirsin. (Alternatif olarak [ardakaya.tr](https://ardakaya.tr/#proje/ssdmi-rahat-birak) üzerinden de indirilebilir.)

### 2. Kaynak Koddan Çalıştırma
Python 3.10+ yüklü bir Windows bilgisayarda ek paket zorunluluğu olmadan da açılır (`pywebview` yüklüyse yerel pencerede, değilse izole Edge/Chrome uygulama penceresinde başlar):

```bash
git clone https://github.com/arda0009/ssdmi-rahat-birak.git
cd ssdmi-rahat-birak
python app.py
```

İsteğe bağlı olarak yerel pencere paketi için:
```bash
pip install -r requirements.txt
python app.py
```

---

## Proje Yapısı

```text
ssdmi-rahat-birak/
├── app.py              # Masaüstü başlatıcı (pywebview / izole Edge app penceresi)
├── core/
│   ├── scanner.py      # Paralel os.scandir tarama motoru ve junction koruması
│   ├── analyzer.py     # Kategori/risk kuralları ve 3 aşamalı blake2b kopya avcısı
│   ├── cleaner.py      # Sürücü okuma, sistem koruma kilidi, Geri Dönüşüm Kutusu API
│   ├── history.py      # SQLite tarama geçmişi ve klasör büyüme farkları
│   └── server.py       # Yerel HTTP API ve statik arayüz sunucusu
├── ui/                 # HTML5 / CSS / Canvas Treemap & Donut grafik arayüzü
├── tests/              # Otomatik birim ve API testleri
└── assets/             # Kapak görseli ve uygulama ikonu
```

---

## Testler

```bash
python tests/test_core.py -v
```

---

Geliştiren: **Arda Kaya** — [ardakaya.tr](https://ardakaya.tr)
