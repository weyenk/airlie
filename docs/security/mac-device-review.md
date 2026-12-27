# Mac device review

This is a review of the code in this tree. It is not an independent review, and it is not a
hosted-release sign-off. An independent review is still required before this is offered on a
hosted service.

## What was checked

- Pairing stores only SHA-256 digests of the one-time code and the device token.
- A device belongs to one person. Listing, renaming, revoking, and starting a chat refuse another person's Mac.
- The Mac dials out. The server does not open a connection to the Mac.
- A command runs only when the Mac's own rules allow it, or when that exact command was approved once. A shell chain asks. `git push` and `gh pr create` are refused as ordinary commands.
- A push or a pull request runs only after the Mac checks a passkey signature over the repo, branch, head, commits, and files. The Mac uses the relying party and origin from the address typed at pairing, and the passkeys saved at that moment. A server message that says the push was approved is not enough.
- Without a valid signature, the push is recorded and waits for `airlie device approve-push` or the menu bar. The server cannot call that approval.
- File operations stay inside the checkout and refuse credential folders. Commands run only when the sandbox is available, and reads of those folders are denied.
- Each operation id is journaled. A repeated id returns the stored result. A crash marks a running operation interrupted and does not rerun it.
- Telegram sends the approval-page link for a Mac push. A tap does not approve that push.

## What this review does not cover

- No independent reviewer has signed this.
- The menu bar app was signed with a local Apple Development identity and `codesign --verify` passed. That is not a Developer ID signature. Notarization and a signed update were not run.
- An approved command can still harm the machine with the access that command has. A test command runs the repository's own code.
- One-time approvals in the web app and Telegram trust the server for ordinary commands. Pushes and standing rules do not.
- The passkey saved at pairing is only as trustworthy as the server at that moment.
- The phone's passkey prompt does not show the repo, branch, commits, or files. The approval page does, and the Mac binds the signature to that exact request.

## Release bar

Do not offer Mac connections on the hosted service until an independent review is done and the installer is signed and notarized.
