# Changelog

<p align="center">
  <a href="../en/CHANGELOG.md">English</a> ·
  <a href="CHANGELOG.md"><b>Bahasa Indonesia</b></a>
</p>

Semua perubahan penting pada PyLeys dicatat di sini. Format mengikuti
[Keep a Changelog](https://keepachangelog.com/), dan versioning mengikuti
[Semantic Versioning](https://semver.org/).

## [0.1.0a2] - 2026-11-29

### Fixed

- Kode dokumentasi, README.md bermasalah dalam menampilkan dokumentasi.

## [0.1.0a1] - 2026-11-29

### Ditambahkan

- Package dan API publik PyLeys
- Pairing QR dan nomor telepon dengan persistence auth multi-device
- Reconnect otomatis dengan backoff terbatas setelah transport tertutup tak terduga
- Enkripsi/dekripsi pesan Signal E2E untuk 1:1 dan grup
- API terpadu `send_message()` untuk teks, media, tombol, list, native flow,
  carousel, event, produk, poll, lokasi, kontak, reaction, edit, delete, pin,
  dan pesan protobuf mentah
- Message builder fluent di `pyleys.messages` untuk payload pengiriman umum
- Ekstraksi pesan kutipan dan dukungan pengiriman `quoted=`
- Dukungan kirim/download media untuk gambar, video, audio, voice note, stiker,
  stiker-audio, dan dokumen
- Backend auth SQLite dan cache chat/kontak/pesan lokal yang durable
- API helper grup, komunitas, newsletter, profil bisnis, katalog, profil, call-link,
  dan app-state
- Payload publik dan tipe event bertipe di `pyleys.types`
- Builder Rich HTML/Rich Response eksperimental dengan peringatan kompatibilitas
  eksplisit untuk perangkat dan versi WhatsApp yang tidak mendukung
- Dokumentasi bilingual dengan default Inggris dan terjemahan Indonesia

### Diubah

- Susunan package dikelompokkan mengikuti layer Baileys: `defaults`, `socket`,
  `types`, `utils`, `media`, `usync`, `wabinary`, `signal`, `auth`, `appstate`,
  `messages`, `connection`, dan `proto`
- Helper runtime dipindahkan dari `pyleys.util` ke `pyleys.utils`
- Konfigurasi socket dan helper komunitas dipindahkan ke `pyleys.socket`
- Helper handshake dipindahkan ke `pyleys.connection`
- Helper media dipindahkan ke `pyleys.media`
- Helper USync dipindahkan ke `pyleys.usync`

### Diperbaiki

- Dokumentasi Rich HTML sekarang memakai HTML statis dan memperingatkan bahwa
  JavaScript tidak dijamin berjalan
- Pengiriman pesan Rich memunculkan warning runtime saat bergantung pada format
  Rich Response internal WhatsApp
- Ekstraksi teks yang dapat dibaca mencakup pesan tombol, list, native-flow, dan
  rich-response

### Keamanan

- Auth state, key, kode QR, dan data akun tidak boleh di-commit atau dibagikan
- Rich HTML diperlakukan sebagai eksperimental karena memakai format internal
  WhatsApp yang tidak terdokumentasi

