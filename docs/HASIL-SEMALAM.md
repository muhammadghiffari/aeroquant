# Hasil kerja: aeroquant

Cabang lokal `final/end-to-end`. Belum di-push, belum ada pull request.

## Yang sudah jalan, dengan bukti

- Satu perintah menjalankan satu siklus penuh tanpa kunci, akun atau `.env`: `python run_cycle.py --replay fixtures/days/approved.json`. Hasilnya satu laporan HTML.
- Ada 7 hari contoh, semuanya berakhir dengan keputusan yang diharapkan. Harganya **buatan program**, bukan harga pasar.
- Program yang mati di tengah jalan bisa dilanjutkan tanpa mengirim order dua kali.
- Posisi ditutup sebelum kedaluwarsa, juga kalau semua model gagal menjawab.
- 6 serangan lewat berita tidak menghasilkan satu order pun.
- Bukti: @COUNT@ test lulus dan `ruff check .` bersih, dari clone baru dengan Python 3.11.
- Pemeriksa terpisah menemukan 6 masalah penting, terutama pada penutupan posisi. Semuanya sudah diperbaiki.

## Yang belum

- **Belum pernah dicoba dengan layanan asli**: model Anthropic, akun paper Alpaca, dan CI di GitHub. Tes memakai tiruan.
- Validator belum dijalankan dengan harga asli.
- Belum ada perekam data pasar. Tanpa berkas buatanmu, `--broker paper` tidak bisa membuka posisi.
- 11 masalah kecil yang diketahui ada di bagian akhir `docs/PROGRESS.md`. Baca dulu sebelum memakai `--broker paper`.

Program ini tidak menjanjikan untung.

## Yang harus kamu lakukan

Langkah lengkapnya ada di `docs/HUMAN.md`.

1. Ganti kunci yang pernah dipakai lewat gateway lama.
2. Bicarakan dengan Radith soal alamat server di cabangnya, sebelum repo dibuka untuk umum.
3. Tanya Amil, Radith dan Raka apakah nama dan kalimat tentang mereka di README sudah benar.
4. Baca cabang ini, push, tunggu CI hijau, lalu merge ke `main`.
5. Kalau mau: coba akun paper dan validator dengan data asli.
