# Cek strategi Iron Condor XSP

Dicek 24 Desember 2026 pada branch `strategy/ghiffari`, commit `ec5c6aa`. Repo tidak diubah. `PRD-final.md` tetap yang berlaku; file ini hanya masukan.

## Apakah gagal?
Belum pernah jalan utuh, jadi belum bisa disebut untung atau rugi.

- Kodenya ada: pemilihan kontrak, penjaga risiko, pengiriman order, tutup paksa, dan alur LangGraph. 224 tes lulus saat dijalankan ulang.
- Satu siklus nyata selalu berakhir tanpa transaksi, karena `StubEvidenceGatherer` mengembalikan data kosong.
- Tidak ada perintah untuk menjalankan satu siklus.
- `win_rate_validator.py` berhenti di `load_data()`, jadi aturan strateginya belum pernah diuji dengan data.
- Repo dan arsip tidak memuat catatan transaksi Iron Condor.

## Masalah di kode
| Temuan | Bukti | Sudah ada di PLAN? |
|---|---|---|
| Rugi maksimum dihitung terlalu besar. `_compute_max_loss_from_legs` menjumlahkan sisi put dan call, dan kreditnya tidak dikali 100 | Contoh di tes repo: kode menghitung $1.996, seharusnya $609 | Belum |
| Batas selisih bid-ask 5% per kaki sangat ketat untuk kaki pelindung yang murah | Perkiraan Black-Scholes, XSP 770, IV 20%, 3 hari, lebar 5: kaki put pelindung sekitar $0,53, jadi selisih maksimal hanya sekitar $0,03. Perlu dicek dengan chain asli | Belum |
| `DefaultExitPolicy` belum dipanggil di mana pun. Kalau diisi biaya menutup posisi, arahnya terbalik: dijual 1,00 lalu naik ke 2,30 (rugi) dibaca "ambil untung" | Dijalankan langsung | Ya, Task 2. Pemanggilannya di Task 5 |
| Bull put spread dan bear call spread diizinkan, tetapi pembuatnya hanya membuat Iron Condor | `XSPCandidateBuilder` | Belum |
| Validator memakai hari kalender sebagai hari bursa | `exit_idx = i + dte` | Ya, Task 8 |

Kesalahan pertama ke arah aman: transaksi lebih sering ditolak, bukan lebih berisiko. Tetap harus benar, karena project ini menjual ketelitian penjaga risikonya.

## Riset pendekatan
Bukan saran investasi.

| Pendekatan | Yang ditemukan | Cocok untuk project ini? |
|---|---|---|
| Iron Condor | Indeks CNDR dari Cboe: 0,9% per tahun selama 10 tahun sampai Okt 2026, di bawah surat utang jangka pendek 2,4% [1]. Indeks itu bulanan, sedangkan project ini 1-5 hari, jadi bukan bukti langsung | Ya, sebagai contoh kasus. Empat kaki dan dua sisi menguji penjaga risiko lebih lengkap |
| Iron Condor 0DTE | Satu studi SPX 2016-2024: premi varians ada, tetapi habis oleh biaya transaksi [2, sumber sekunder] | Tidak. Aturan project juga melarang 0DTE |
| Bull put spread | Dua kaki, biaya lebih kecil, lebih sederhana. Tetap berisiko besar saat pasar turun. Tidak ditemukan perbandingan setara dengan Iron Condor | Cadangan |
| Jual put penuh (indeks PUT) | Bukan spread, modal dan kerugiannya jauh lebih besar | Tidak. Melanggar aturan rugi terbatas |

Alpaca kini mendukung XSP di paper dan live [3], dan multi-leg dengan tanggal jatuh tempo yang sama [4]. Status perbaikan bug settlement di paper trading belum bisa dipastikan, jadi aturan tutup paksa tetap dipakai.

## Rekomendasi
**Pertahankan Iron Condor XSP, tetapi sebagai contoh kasus untuk menunjukkan pengaman AI, bukan strategi yang dijual sebagai menguntungkan.** Ini sejalan dengan PRD-final. Mengganti strategi tidak menyelesaikan masalah utamanya, yaitu alurnya belum tersambung.

Usulan tambahan untuk PLAN. Nomor 1 dan 2 sudah masuk Task 2. Nomor 3 belum, menunggu persetujuan Ghiffari:
1. Task 2: perbaiki rumus rugi maksimum, dengan contoh hitungan tangan. Rumus Iron Condor: (lebar terbesar dikurangi kredit) x 100 x jumlah kontrak.
2. Task 2: cek batas bid-ask 5% dengan chain asli atau rekaman. Kalau terlalu ketat, catat alasan nilai barunya di `docs/DECISIONS.md`.
3. Task 2: hapus dua jenis spread yang tidak dibuat, atau buat. Saran: hapus.

## Siapa mengerjakan apa
- Ghiffari: Iron Condor XSP multi-agent (`TEAM-ONBOARDING.md`, dan riwayat commit branch ini).
- Raka, Amil, dan Radith: strategi mereka sendiri, bukan karya Ghiffari. Repo hanya punya branch Amil dan Radith.

## Sumber
1. https://www.allinvestview.com/articles/iron-condor-guide/ (hitungan penulisnya dari data harian Cboe)
2. https://breakingnasdaq.beehiiv.com/p/the-0dte-illusion (ringkasan studi Frankfurt School; studinya sendiri belum dibaca)
3. https://alpaca.markets/support/will-we-offer-index-options
4. https://docs.alpaca.markets/docs/index-options
