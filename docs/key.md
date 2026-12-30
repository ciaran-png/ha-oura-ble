# Your ring's key

The ring gives its measurements only to a device that has its key: 32
characters that were made when the ring was set up. The Oura app keeps the key
on the phone, and a backup of an iPhone contains it. You need it once.

Do this with your own ring and your own phone. Whoever has the key and is near
the ring can read it, so treat the key like a password.

## 1. Back up the iPhone to your computer

A backup in iCloud does not help here. Connect the iPhone to the computer with
a cable.

- **Mac:** open the Finder and choose the iPhone in the sidebar.
- **Windows:** open the **Apple Devices** app or iTunes, and choose the iPhone.

Under **General**, choose to back up all of the data on the iPhone to this
computer. Turn on **Encrypt local backup** and choose a password that you will
remember: the phone uses it for later backups too. Then choose **Back Up Now**.

The key finder also reads a backup without encryption. But such a backup leaves
everything that is on your phone unprotected on the computer.

## 2. Run the key finder

Open [find_ring_key.py](../tools/find_ring_key.py), choose **Download raw
file**, and run it in a terminal. It needs Python 3.9 or newer. It has not been
tried with a real backup yet, so please
[report](https://github.com/ciaran-png/ha-oura-ble/issues/new/choose) how it
goes, without the key.

- **Mac:** `python3 ~/Downloads/find_ring_key.py`

  If the Mac offers to install the command line developer tools, accept: Python
  comes with them.
- **Windows:** `py Downloads\find_ring_key.py`

  For an encrypted backup it also needs the Python package `cryptography`. It
  tells you how to install it.

It names the phone and the day of the backup, asks for the password of the
backup, and asks again before it shows the key. It only reads the backup,
changes nothing in it, and sends nothing anywhere. The password is not kept.

| It says | What to do |
| --- | --- |
| There is no iPhone backup here | Make one first. If it is in another place, add `--backup` and the folder |
| This computer does not let the terminal read the backups | On a Mac, open **System Settings > Privacy & Security > Full Disk Access**, turn on the terminal, and start it again. Turn it off again when you are done |
| This password does not open the backup | It is the password of the backup, not the code of the phone |
| There is no ring key in this backup | Use a backup of the iPhone that the ring is set up with |
| No key was found, but a backup was skipped | It is encrypted, and no password was entered. Start again and enter the password of the backup |

## 3. Give the key to Home Assistant

Paste the key into the setup of the ring, then close the terminal. If the
backup is not encrypted and you do not need it, delete it under **Manage
Backups** in the window where you made it.

The ring gets a new key when it is reset or set up as a new ring. Make a new
backup and run the key finder again. Home Assistant asks for the new key, or says
that the ring has to be paired again: then choose **Reconfigure** in the menu of
the ring and enter it there.

## Android

On an Android phone only the Oura app itself can read the place where it keeps
the key. There are no steps for Android here.
