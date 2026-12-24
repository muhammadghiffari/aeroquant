# Langkah yang hanya bisa dikerjakan pemilik

Yang paling singkat ada di atas. Tiga langkah terakhir boleh dilewati.

Semua perintah dijalankan di PowerShell, di folder repo ini.

## 1. Tanya tiga orang soal nama mereka
README menyebut Amil, Radith dan Raka. Tanya masing-masing: apakah namanya boleh ada di sana, dan apakah kalimatnya benar?
- Kalimat tentang Amil dan Radith dibuat dari isi cabang mereka.
- Raka tidak punya cabang atau commit di repo ini, jadi README hanya mengatakan itu. Kalau kamu tahu apa yang dikerjakan Raka, ganti kalimatnya.
- Cabang `strategy/radith` disebut tanpa tautan, karena di sana ada alamat server.

## 2. Ganti kunci lama
Anggap semua kunci yang pernah dipakai lewat gateway lama sudah diketahui orang lain.
1. **Anthropic:** buka https://platform.claude.com/keys/api-keys, buat kunci baru, lalu hapus yang lama. Kunci baru hanya ditampilkan sekali, jadi langsung simpan di `.env`.
2. **Featherless**, hanya kalau pernah kamu pakai: masuk ke https://featherless.ai, cari bagian kunci API di pengaturan akunmu, lalu lakukan hal yang sama.

## 3. Sepakati alamat server dengan Radith
Lakukan ini sebelum repo dibuka untuk umum. Berkas `docs/START-HERE.md` di cabang `strategy/radith` memuat alamat publik sebuah server di 4 baris. Cabang itu milik Radith, jadi tidak ada yang diubah di sana.
1. Sepakati dengan Radith untuk menghapus baris-baris itu.
2. Menghapus baris tidak membersihkan riwayat git. Cari tahu apakah server itu masih dipakai, lalu putuskan apakah riwayatnya perlu diurus.

## 4. Periksa batas 5% dengan harga opsi asli
Batas selisih harga beli dan jual baru dicoba dengan harga buatan, karena tidak ada kunci.
1. Saat bursa buka, lihat opsi XSP yang berakhir 1 sampai 5 hari lagi di dasbor Alpaca.
2. Ambil satu put dan satu call dengan delta sekitar 0.16 (put: -0.16), lalu opsi yang $5 lebih jauh dari harga sekarang. Program ini memilih delta yang sama.
   Kalau dasbor tidak menampilkan delta, hitung strike-nya. Aktifkan dulu lingkungannya seperti di langkah 6, lalu ganti 600 dengan harga XSP, 0.15 dengan volatilitas tersirat (15%) dan 3 dengan jumlah hari:
   `python -c "from data_engine.options_pricing import *; print(put_strike_from_delta(600, 0.15, 3), call_strike_from_delta(600, 0.15, 3))"`
   Hasilnya perkiraan strike put dan call. Kalau volatilitasnya juga tidak ada, pakai angka VIX dibagi 100.
3. Untuk setiap opsi, hitung (ask - bid) / ((ask + bid) / 2).
4. Kalau opsi yang murah biasanya di atas 5%, program ini hampir tidak akan pernah membuka posisi. Pilih batas baru, ubah `max_spread_pct` di `agents/risk_manager.py`, dan tulis alasannya di `docs/DECISIONS.md`.

## 5. Baca, push, pull request, merge
Belum ada yang di-push. Hasil kerja ada di cabang lokal `final/end-to-end`; `main` hanya berisi rencana lama dan dua skrip.
1. Baca perubahannya: `git log --stat origin/strategy/ghiffari..final/end-to-end` untuk daftar commit, dan `git diff origin/strategy/ghiffari...final/end-to-end` untuk isinya.
2. Alamat push di clone ini sengaja dimatikan. Pasang lagi: `git remote set-url --push origin https://github.com/muhammadghiffari/aeroquant`.
3. Push cabangnya: `git push -u origin final/end-to-end`.
4. Buka pull request ke `main`, tunggu sampai CI hijau, lalu merge.

## 6. Kalau mau: validator dengan harga asli
Ini belum dijalankan. Syarat sumber datanya diperiksa pada 24 Desember 2026: FRED menandai seri S&P 500 "pre-approval required" (https://fred.stlouisfed.org/series/SP500) dan melarang isinya disimpan (https://fred.stlouisfed.org/legal/), dan Cboe meminta izin sebelum isinya dipakai (https://www.cboe.com/use-of-content). Menerima syarat seperti itu adalah keputusanmu, jadi baca dulu halamannya.

Kalau kamu punya data yang boleh dipakai:
1. Aktifkan lingkungan Python: `.venv\Scripts\Activate.ps1`. Kalau PowerShell menolaknya, pakai `.venv\Scripts\python.exe` sebagai ganti `python` di semua perintah.
2. Buat CSV dengan kolom `date,close,vix` (harga penutupan harian S&P 500 dan VIX).
3. Jalankan `python win_rate_validator.py <berkasmu>`.

Jangan taruh berkas itu di repo kalau sumbernya tidak mengizinkan data dibagikan.

## 7. Kalau mau: satu siklus di akun paper
Ini belum pernah dijalankan, karena perlu kuncimu. Tidak ada uang asli yang dipakai.

**Awas:** `--broker paper` juga menutup posisi opsi di akun itu yang tidak dibuka oleh program ini. Pakai akun paper khusus. Baca dulu "Known limits" di `docs/PROGRESS.md`.
1. Aktifkan lingkungan Python: `.venv\Scripts\Activate.ps1` (kalau ditolak, lihat langkah 6).
2. Salin `.env.example` menjadi `.env`, lalu isi kunci paper, nomor akun (dimulai dengan PA) dan kunci Anthropic.
3. Buat berkas data pasar asli dengan bentuk seperti di `data_engine/recorded.py`, dengan `"generated": false`, dan umurnya kurang dari 5 menit. Program ini tidak punya perekam data. Bagian tersulit adalah volatilitas tersirat XSP selama satu tahun.
4. Saat bursa buka, jalankan `python run_cycle.py --replay <berkasmu> --model live --broker paper --max-usd 1.00`, dan biarkan berjalan sampai berhenti sendiri.
5. Kalau muncul baris `ERROR` dengan kata "Close the position by hand in Alpaca", program tidak bisa menutup posisi, atau order penutupnya belum terisi. Baris itu menyebut kontraknya. Tutup posisi itu sendiri di dasbor Alpaca sebelum opsinya berakhir. Kalau masih ada order penutup yang berjalan untuk kontrak itu, batalkan dulu.
6. Kalau program berhenti saat posisi masih terbuka, jalankan `python run_cycle.py --broker paper`. Perintah ini hanya mengawasi dan menutup.
7. Selama program berjalan, jangan beli atau jual sendiri kontrak yang sama di akun itu, kecuali diminta di langkah 5. Alpaca menggabungkan kontrak yang sama menjadi satu posisi, jadi program tidak bisa membedakan punyamu dan punyanya. Program bisa mengira posisinya rusak, lalu menutupnya terlalu cepat atau menutup posisi yang kamu buka.

## 8. Kalau mau: hapus kode yang tidak dipakai
`execution/scheduler.py` tidak dipakai oleh perintah mana pun; `execution/monitor.py` sudah mengerjakan hal yang sama. Mau dihapus bersama tesnya (sekitar 650 baris), atau dibiarkan? Itu pilihanmu.
