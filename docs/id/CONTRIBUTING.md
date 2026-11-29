# Kontribusi

<p align="center">
  <a href="../en/CONTRIBUTING.md">English</a> ·
  <a href="CONTRIBUTING.md"><b>Bahasa Indonesia</b></a>
</p>

Terima kasih telah berkontribusi. PyLeys adalah client WhatsApp Web tingkat protokol,
sehingga keamanan, privasi, dan pencegahan penyalahgunaan sama pentingnya dengan
kualitas kode.

PyLeys dikelola di
[`Elang-elang/PyLeys`](https://github.com/Elang-elang/PyLeys). Gunakan issue dan
pull request GitHub, serta koordinasikan perubahan besar dengan maintainer sebelum
memulai pekerjaan.

## Aturan Dasar

- Jangan commit auth state WhatsApp, kode QR, database sesi, key, atau data akun.
- Jangan menambahkan fitur yang memfasilitasi spam, otomasi tanpa izin, scraping, atau penyalahgunaan massal.
- Jaga dependency runtime tetap minimal. Dependency khusus development diperbolehkan.
- Jaga perubahan perilaku protokol dan API publik tetap fokus; refactor yang tidak terkait harus dipisah.
- Hapus rahasia dari log, screenshot, issue, dan fixture test. JID biasanya aman; key tidak.

## Setup Pengembangan

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Quality Gate

Jalankan ini sebelum menganggap perubahan selesai:

```bash
ruff check .
ruff format --check .
python -m mypy src/pyleys
python -m pytest -q
```

Pasang hook pre-commit opsional saat mengerjakan perubahan yang lebih panjang:

```bash
pre-commit install
```

Workflow CI menargetkan Python 3.11 sampai 3.13.

## Struktur Proyek

Package mengikuti batas layer Baileys. Lihat tabel di
[`README.md#susunan-proyek`](README.md#susunan-proyek). Ringkasnya:

- `pyleys/types/` berisi tipe payload publik dan event.
- `pyleys/socket/` berisi `WASocket`, `SocketConfig`, dan helper komunitas.
- `pyleys/defaults/` berisi identitas browser dan konstanta protokol.
- `pyleys/utils/` berisi helper async, byte, event, dan JSON bersama.
- `pyleys/messages/` berisi parsing WAProto dan message builder.
- `client.py` adalah facade tingkat tinggi; layer bawah adalah detail implementasi.

Import objek publik dari `pyleys` bila memungkinkan. Hindari menambahkan compatibility
shim di root untuk perpindahan modul internal kecuali kompatibilitas API membutuhkannya.

## File Generated

Dua file digenerate dan dikecualikan dari lint/type-check:

- `src/pyleys/wabinary/constants.py` (tabel token dari Baileys)
- `src/pyleys/proto/WAProto_pb2.py` (output protoc)

Untuk regenerate:

```bash
git clone https://github.com/WhiskeySockets/Baileys.git /path/to/Baileys
python3 tools/gen_wabinary_constants.py --baileys /path/to/Baileys
python3 tools/patch_waproto_for_protoc.py
protoc -Iproto --python_out=src/pyleys/proto proto/WAProto.proto
```

## Pedoman Desain API

- Utamakan API `async` pada permukaan publik.
- Jaga API yang menghadap pengguna tetap stabil di `src/pyleys/client.py` dan perlakukan layer bawah sebagai internal.
- Ikuti aturan nama yang ada: kelas `PascalCase`, fungsi/method/field `snake_case`, konstanta `SCREAMING_SNAKE_CASE`.
- Bersikap konservatif terhadap breaking change, bahkan sebelum 1.0. Dokumentasikan alasan dan langkah migrasinya.
- Tambahkan atau perbarui test saat mengubah penanganan protokol, serialisasi pesan, auth, atau jalur media.

## Dokumentasi

Bahasa Inggris adalah bahasa default di root. Dokumen bilingual utama berada di
`docs/en/` dan `docs/id/`. Saat perilaku berubah, perbarui kedua versi bahasa atau
tandai halaman terjemahan sebagai belum selesai.

## Melaporkan Bug

Buka issue GitHub dengan laporan minimal berisi:

- versi Python dan sistem operasi
- versi `pyleys` dari `pyleys.__version__`
- langkah reproduksi minimal
- perilaku yang diharapkan dan yang terjadi
- log relevan tanpa auth state, key, kode QR, dan data pribadi
