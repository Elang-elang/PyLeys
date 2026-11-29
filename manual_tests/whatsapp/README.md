# WhatsApp live-test workspace

This folder is for manual tests against a real WhatsApp account. It is separate
from the regular unit-test suite and contains no credentials or media by default.

Use a dedicated PyLeys linked-device session here. Do not copy either your
primary session or an existing test session into this folder. The generated
`auth.json` and `messages.sqlite3` are ignored by Git.

## Text round trip

Set the second account's number as an international number or full JID, then
run the script from the repository root:

```sh
PYLEYS_TEST_TARGET_JID=6285xxxxxxxx@s.whatsapp.net python manual_tests/whatsapp/smoke_message.py
```

The first run creates `auth.json` and may display a QR code in the terminal.
Link that device with the account intended for testing. The script sends a
unique text marker to the configured target and waits up to five minutes for
that target to reply with the same marker. It then disconnects.

To use a different dedicated auth file, set `PYLEYS_TEST_AUTH_FILE`. This
script does not use the repository's existing auth folders.

## Link the dedicated test device by pairing code

The pairing script uses `Browsers.android()` and creates a separate
`auth-android.json` session. Request a code for the second account and keep the
process running while linking it:

```sh
python manual_tests/whatsapp/request_pairing_code.py 6285194288295
```

On the phone, open **Linked devices → Link a device → Link with phone number
instead**, then enter the printed code. The script waits for WhatsApp's
registration update and leaves the connection open so the phone can finish
loading. Confirm that the device appears under Linked devices before stopping
the script; a server event alone is not proof that the phone completed pairing.

## Live-test checklist

- [ ] Text round trip to the second account
- [ ] `event` message in a test group; verify rendering and attendee response
- [ ] `product` message using a real product ID and image from the linked
      WhatsApp Business catalog
- [ ] Album after its multi-message sending path is implemented
- [ ] Payment invite/request only if the account exposes that feature
- [ ] Confirm the `Browsers.android()` device appears under Linked devices

Do not use a real payment transfer for protocol testing.
