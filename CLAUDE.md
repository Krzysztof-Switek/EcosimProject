# EcosimProject — rules for Claude

## The server is the only place the app runs (hard rule, 2026-12-16)

- The app and all model data live ONLY on the MIR server (ecosim.mir.gdynia.pl,
  SSH alias `ecosim-mir`, run via Windows OpenSSH: `cmd /c "ssh -o BatchMode=yes ecosim-mir ..."`).
  Data: `/srv/ecosim/data/shared`, app profile: `/srv/ecosim/profile/profiles/default/`.
- This machine holds source code and git only. Do NOT start the local backend/frontend,
  do NOT register, scan or activate data sources locally, do NOT recreate `~/.ecosim`.
- Questions about "our data" or "what the app shows" are answered from the server.
  Before proposing any scan or download, say which machine and check it there first.
- Workflow: edit code -> run pytest / `npx tsc --noEmit` locally (tests use temp dirs) ->
  the user commits -> deploy to the server only after the user explicitly confirms.
- Do not use OneDrive at all: never read, list, measure or plan from OneDrive folders.
  Data that is not on the server reaches it through the app's upload.
