# Langkah yang hanya bisa dikerjakan pemilik

Yang paling singkat ada di atas. Dua langkah terakhir boleh dilewati.

## 1. Tanya tiga orang soal nama mereka
README menyebut Amil, Radith dan Raka. Tanya masing-masing: apakah namanya boleh ada di sana, dan apakah kalimatnya benar?
- Kalimat tentang Amil dan Radith dibuat dari isi cabang mereka.
- Raka tidak punya cabang atau commit di repo ini, jadi README hanya mengatakan itu. Kalau kamu tahu apa yang dikerjakan Raka, ganti kalimatnya.
- Cabang `strategy/radith` disebut tanpa tautan, karena di sana ada alamat server.

## 2. Ganti kunci lama
Anggap semua kunci yang pernah dipakai lewat gateway lama sudah diketahui orang lain. Buat kunci baru di situs penyedianya, lalu hapus yang lama.

## 3. Sepakati alamat server dengan Radith
Lakukan ini sebelum repo dibuka untuk umum. Berkas `docs/START-HERE.md` di cabang `strategy/radith` memuat alamat publik sebuah server di 4 baris. Cabang itu milik Radith, jadi tidak ada yang diubah di sana.
1. Sepakati dengan Radith untuk menghapus baris-baris itu.
2. Menghapus baris tidak membersihkan riwayat git. Cari tahu apakah server itu masih dipakai, lalu putuskan apakah riwayatnya perlu diurus.

## 4. Periksa batas 5% dengan harga opsi asli
Batas selisih harga beli dan jual baru dicoba dengan harga buatan, karena tidak ada kunci.
1. Saat bursa buka, lihat opsi XSP yang berakhir 1 sampai 5 hari lagi di dasbor Alpaca.
2. Ambil satu put dan satu call dengan delta sekitar 0.20, lalu opsi yang $5 lebih jauh dari harga sekarang.
3. Untuk setiap opsi, hitung (ask - bid) / ((ask + bid) / 2).
4. Kalau opsi yang murah biasanya di atas 5%, program ini hampir tidak akan pernah membuka posisi. Pilih batas baru, ubah `max_spread_pct` di `agents/risk_manager.py`, dan tulis alasannya di `docs/DECISIONS.md`.

## 5. Baca, push, pull request, merge
Belum ada yang di-push. Hasil kerja ada di cabang lokal `final/end-to-end`; `main` hanya berisi rencana lama dan dua skrip.
1. Baca perubahannya: `git log --stat origin/strategy/ghiffari..final/end-to-end`.
2. Alamat push di clone ini sengaja dimatikan. Pasang lagi: `git remote set-url --push origin https://github.com/muhammadghiffari/aeroquant`.
3. Push cabangnya: `git push -u origin final/end-to-end`.
4. Buka pull request ke `main`, tunggu sampai CI hijau, lalu merge.

## 6. Kalau mau: validator dengan harga asli
Ini belum dijalankan. Syarat sumber datanya diperiksa pada 24 Desember 2026: FRED menandai seri S&P 500 "pre-approval required" dan melarang isinya disimpan, dan Cboe meminta izin sebelum isinya dipakai. Menerima syarat seperti itu adalah keputusanmu.

Kalau kamu punya data yang boleh dipakai, buat CSV dengan kolom `date,close,vix` (harga penutupan harian S&P 500 dan VIX), lalu jalankan `python win_rate_validator.py <file>`. Jangan taruh berkas itu di repo kalau sumbernya tidak mengizinkan data dibagikan.

## 7. Kalau mau: satu siklus di akun paper
Ini belum pernah dijalankan, karena perlu kuncimu. Tidak ada uang asli yang dipakai.

**Awas:** `--broker paper` juga menutup posisi opsi di akun itu yang tidak dibuka oleh program ini. Pakai akun paper khusus. Baca dulu "Known limits" di `docs/PROGRESS.md`.
1. Salin `.env.example` menjadi `.env`, lalu isi kunci paper, nomor akun (dimulai dengan PA) dan kunci Anthropic.
2. Buat berkas data pasar asli dengan bentuk seperti di `data_engine/recorded.py`, dengan `"generated": false`, dan umurnya kurang dari 5 menit. Program ini tidak punya perekam data. Bagian tersulit adalah volatilitas tersirat XSP selama satu tahun.
3. Saat bursa buka, jalankan `python run_cycle.py --replay <your file> --model live --broker paper --max-usd 1.00`, dan biarkan berjalan sampai berhenti sendiri.
4. Kalau program berhenti saat posisi masih terbuka, jalankan `python run_cycle.py --broker paper`. Perintah ini hanya mengawasi dan menutup.
