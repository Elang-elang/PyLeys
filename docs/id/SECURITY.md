# Kebijakan Keamanan

<p align="center">
  <a href="../en/SECURITY.md">English</a> ·
  <a href="SECURITY.md"><b>Bahasa Indonesia</b></a>
</p>

## Pembaruan Keamanan

PyLeys dikelola di
[`Elang-elang/PyLeys`](https://github.com/Elang-elang/PyLeys) dan didistribusikan
sebagai `pyleys`.

Perbaikan keamanan diterapkan ke snapshot source terbaru secara best-effort.

## Melaporkan Kerentanan

Jangan mempublikasikan detail kerentanan, auth state, key, kode QR, atau data akun
di tempat publik.

Gunakan GitHub private vulnerability reporting atau kontak privat maintainer,
bukan issue publik. Sertakan:

- file atau jalur protokol yang terdampak
- langkah reproduksi
- dampak dan apakah data akun terekspos
- proof of concept minimal tanpa rahasia

## Data Sensitif

Anggap hal berikut sebagai rahasia:

- folder auth dan file sesi JSON/SQLite
- material identity, session, sender-key, dan pre-key Signal
- kode pairing dan payload QR
- message key dan media hasil dekripsi

Jangan commit file tersebut atau melampirkannya pada laporan. Jauhkan folder auth
dari version control dan batasi permission filesystem di mesin bersama.

File auth dan database SQLite memakai permission yang ketat, tetapi PyLeys tidak mengenkripsi isinya. Anggap akses filesystem, backup, dan salinan sesi sebagai risiko kebocoran kredensial.

## Penyalahgunaan dan Keamanan

Ini adalah implementasi client WhatsApp Web tidak resmi. Fitur yang dapat memfasilitasi
spam, otomasi tanpa izin, scraping, atau pengambilalihan akun dapat ditolak meskipun
secara teknis memungkinkan. Maintainer juga dapat menghapus fitur yang menimbulkan
risiko penyalahgunaan atau keamanan yang tidak dapat diterima.
