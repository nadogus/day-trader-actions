# GitHub Actions altyapısı

Bu klasör, orijinal Day Trader Skills araçlarını
([Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill))
Claude, Claude Code veya herhangi bir yapay zekâ API'si olmadan GitHub
Actions üzerinde Python 3.13 ile çalıştırır. Kökteki 11 `trader-*` klasörü,
`tests/`, `README.md`, `LICENSE` ve `.claude-plugin/` orijinalden
değiştirilmeden kopyalandı. Tek ek `.github/` klasörüdür.

## Otomatik zamanlamalar (America/New_York, yaz/kış saati GitHub tarafından)

| Workflow | Zaman | Orijinal komut | Kaynak |
| --- | --- | --- | --- |
| `universe.yml` | Pazartesi 07:00 | `scan.py universe` | scanner SKILL.md: "Once a week or so" |
| `daily.yml` | Pzt-Cum 08:00 | `scan.py daily`, sonra `news.py`, sonra `facts.py <watchlist sembolleri>` | scanner: "Before the open"; news: "each morning before the open"; analyst: "the tickers on trader/watchlist.json" |
| `orb.yml` | Pzt-Cum 10:15 | `scan.py orb --at 10:15`, sonra `news.py` | scanner: "10:15 is the classic"; README akışı scanner -> news |
| `shadow.yml` | Pzt-Cum 16:20 | gölge takip: 10:15 ORB listesine orijinal `entry.py check` ve `exit.py plan`, sonra günün gerçek 5 dakikalık mumları | sanal, broker yok |
| `tests.yml` | her push | `python -m unittest discover -s tests -v` | README |
| `run.yml` | elle | seçilen aracı yazılan argümanlarla | |

`daily` ve `orb` hafta sonu ve NYSE tatillerinde (tarayıcının kendi takvimi)
hiçbir şey çalıştırmaz ve bunu not olarak yazar. ORB'nin kesim saati GitHub
geç başlasa bile 10:15'tir (`--at 10:15`).

## Otomatik çalışmayanlar ve nedenleri

- `trader-entry`, `trader-exit`, `trader-timemachine`: orijinal akışta
  kullanıcı bir grafiği kendisi seçer ("Never pick for them"). Otomasyon hisse
  seçmez. `run.yml` ile elle çalıştırılabilir.
- `trader-budget`, `trader-risk`: kullanıcının kendi limitlerini
  (`trader/config.json`) ve bir işlem planını ister. Public repoya kişisel
  finans bilgisi konmadığı için otomatik çalışmaz.
- `trader-alerts`: kullanıcının kuracağı alarm kurallarını ve açık bir planı
  ister.
- `trader-broker`: emir gönderir. "Never places orders from a scheduled or
  background task." Hiçbir workflow çağırmaz, `run.yml` listesinde de yoktur.

## Sonuçlar

- Araçlar `results` dalındaki `trader/` klasöründe çalışır. Orijinal akıştaki
  gibi her araç bir öncekinin yazdığını okur.
- Her çalışma `runs/<New York tarihi>/<saat>-<araç>/` altına `run.json`
  (komut, çıkış kodu, süre, stdout, stderr), `stdout.txt`, `stderr.txt` ve
  değişen `trader/` dosyalarının kopyası olarak yazılır. Ayrıca 90 gün
  artifact olarak saklanır.
- Bir araç başarısız olursa iş kırmızı biter. Tarama başarısızsa sonraki
  adımlar eski dosyayı okumaz, "SKIPPED" olarak raporlanır.

## SEC_USER_AGENT

Settings > Secrets and variables > Actions > New repository secret:
`SEC_USER_AGENT` = "Ad Soyad e-posta". Yoksa `trader-analyst` adımı açık bir
uyarıyla bekler. `trader-news` orijinal davranışıyla SEC kısmını atlar ve
bunu yazar. Diğer adımlar çalışmaya devam eder. Secret hiçbir yere yazdırılmaz.

## Gölge takip (shadow.yml)

Para, broker ve emir yok. Her işlem gününün kapanışından sonra 10:15 ORB
listesindeki her hisse için orijinal `trader-entry` (giriş oldu mu, nerede) ve
`trader-exit` (stop = açılış aralığı ortası, hedef = 2R) çalışır. Sonra günün
gerçek 5 dakikalık mumlarında önce stop mu hedef mi geldiğine bakılır:

- Aynı mumda ikisi birden: stop sayılır (kötümser varsayım).
- Stop ya da hedefin ötesine boşlukla açılış: o mumun açılışından çıkılır.
- Hiçbiri: 15:55'te kapanır.
- Taraf başı %0.05 maliyet düşülür.
- Liste 10:15'te çıkar. Ondan önce tetiklenen kurulum eski tetik fiyatından
  alınamaz: giriş 10:15 mumunun açılışından yapılır, stop aynı kalır, hedef
  yeni girişe göre 2R olur. Fiyat o an stopun altındaysa işlem yok
  (`status=stale`). `trades.csv`'deki `entry_time` gerçek giriş saatidir,
  `trigger_time` sinyal saatidir. (11-17'den önceki günler bu kuraldan önce
  eski yöntemle hesaplandı.)
- "İlk 3 sinyal" gerçek saat sırasıyla seçilir (önceden metin sırasıydı:
  "10:00 AM" "9:50 AM"den önce geliyordu).

Sonuçlar `results` dalında: `shadow/trades.csv` (her hisse bir satır) ve
`shadow/summary.md` (kazanma oranı, ortalama R, toplam R, en kötü düşüş; ayrıca
her günün ilk 3 sinyali). Geçmiş bir gün elle yeniden çalıştırılabilir
(Actions > Shadow test > Run workflow > tarih).

### Satış (short) kolu - deneme

`shadow.yml` artık `shadow.py --short` ile çalışır: alışın birebir aynası, sanal.
Orijinal araçlar sadece alış yönünde olduğu için ayna kural `shadow_short.py`
içindedir (orijinal dosyalara dokunulmadı, `trader-*` klasörleri aynı).

- Liste: alış taramasıyla aynı evren (`trader/universe.txt`), aynı 5 dakikalık
  veri, aynı filtreler (en az 5 dolar, hacim tabanı), aynı en çok işlem gören
  200 aday sınırı, aynı 10:15 kesimi. Fark: açılış aralığının ALTINA ilk kapanan
  mum "short sinyali" olur. Liste CANLI, 10:15 işinde (`orb.yml`, alış
  taramasından sonra ayrı bir adım, `continue-on-error`) `shadow_short.py
  --data data` ile kurulur ve `shadow/short_watchlist.json` olarak kaydedilir.
  16:20'de tarama YAPILMAZ: hacim o günün tamamı olurdu (geleceği görmek).
  `shadow.py --short` sadece o günün kayıtlı listesini okur; dosya yoksa ya da
  başka günün ise short kolu o gün atlanır (`today.md`: "short listesi
  10:15'te alinamadi"), alış çıktıları etkilenmez.
- Giriş: `trader-entry` kuralı, grafiğin fiyatları -1 ile çarpılmış hâline
  uygulanır ve sonuç geri çevrilir (aynı 09:45 ile 15:30 pencereleri).
- Plan: stop = aralık ortası (yukarı yuvarlanır), hedef = girişin 2R altı,
  15:55'te kapanış. Aynı mumda stop ve hedef = stop. Maliyet ve "risk yok"
  kuralı alışla aynı. 10:15'ten önce tetiklenen, 10:15 mumunun açılışından
  girilir; fiyat o an stopun üstündeyse işlem yok (`stale`).
- Yeni dosyalar (`results` dalı, `shadow/`): `trades_short.csv` (alışla aynı
  sütunlar), `short_watchlist.json` (10:15'te kaydedilen short listesi). `trades.csv` hiç
  değişmez. `summary.md`'ye "Satış (short) kolu - deneme", karşılaştırma ve
  günlük long/short tabloları eklenir. Önce alış çıktıları (`trades.csv`,
  `summary.md`, `today.md`) yazılır, sonra short kolu çalışır ve `summary.md` /
  `today.md` short bölümüyle yeniden yazılır. Short kolu hata verirse uyarı ve
  sebep yazılır, kayıtlı eski short satırları özette kalır.

Sınırlar:

- Geçmişe dönük doldurma (backfill) yok: liste sadece canlı 10:15'te kurulur
  (Yahoo'nun ücretsiz 5 dakikalık geçmişi de yaklaşık 5 işlem günüdür), kol
  çalıştığı günden itibaren birikir. İş geç başlarsa mumlar yine 10:15'te
  kesilir ama hacim yedeği (Yahoo toplam hacmi) o anki değer olur.
- Gölge takip açığa satış kısıtlarını yok sayar: ödünç hisse bulunamaması,
  ödünç ücreti, SSR (%10 düşüşte uptick kuralı), zor ödünç (HTB) listeleri.
  Gerçek sonuç daha kötü olabilir.
- İki kol birbirinden bağımsızdır. "Birlikte" satırı düz toplamdır, bir
  portföy simülasyonu değildir (sermaye, aynı anda açık pozisyon yok sayılır).
