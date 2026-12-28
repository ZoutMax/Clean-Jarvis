# The Coder: an assistant that writes programs

The tool set **Coder** lets one of Home Assistant's assistants write programs, run them on a Windows PC, install Python packages and use
git, and prepare fixes for JARVIS. Nothing is switched on until you set it up.

- **Programs** run in a closed workspace on the PC. Each person has their own. A program reaches the internet, but not your home network,
  Home Assistant, or anything else on that PC.
- **Changes to JARVIS or Home Assistant** are never made by the assistant. It proposes them: an approver gets a message in the household
  Chat with the reason and every changed line, and presses **Approve** or **Reject**.
- After Approve, JARVIS keeps the old files in `<config>/jarvis/coder/backups`, writes the new ones and runs Home Assistant's configuration
  check. New errors put the old files back. Home Assistant is never restarted: the message says when a restart is needed.
- Secrets, `.storage`, databases and backups cannot be read or changed. Someone who is no administrator gets JARVIS's own program files only
  and sees only their own proposals (an approver also sees what is waiting for them).

## Set it up

You need Windows 11 and Python 3.12 or newer, installed for all users, and Git for Windows if the assistant should use git.

1. Copy the folder `pc/coder` to the PC, for example to `C:\Coder`.
2. In PowerShell as administrator, with the address of your Home Assistant:

       powershell -ExecutionPolicy Bypass -File C:\Coder\setup.ps1 -HomeAssistant 192.0.2.10

   It makes a Windows user for the programs, a key file, the workspace and a firewall rule for Home Assistant's address only.
   Existing files, users and keys are kept when you run it again; `-Remove` takes all of it away except the workspace.
3. Let `python C:\Coder\coder_service.py` start with Windows as LocalSystem. `jarvispc-part.json` is an example entry for a service supervisor;
   a scheduled task at start-up works as well.
4. JARVIS > Settings > Home & Extras > **Coder**: the address (`http://<PC>:8906`), the key, **Save**, **Test**. Choose who approves
   changes; without a choice every administrator does.
5. Settings > Voice assistants > your assistant > Control Home Assistant: tick **Coder**. The model must be able to call tools.

## Good to know

- One command runs 60 seconds, at most 300 when the assistant asks for it. Memory, processor, output and disk space have limits
  (`limits` in `coder.json`).
- Home Assistant's own assistants (Ollama and others) give a model about ten rounds of tool calls per question, and JARVIS cannot raise
  that. The assistant is told to do much in each call and, when a job is not finished, to say what is done and ask for **continue**. The
  workspace files, installed packages and proposals are kept, so it goes on where it stopped. If it stops without saying so, write
  "continue".
- PowerShell does not start in the closed workspace. `cmd`, Python, git and Node.js do.
- The next update of JARVIS replaces its own files. Approved changes of them are therefore kept, one JSON file each, in
  `<config>/jarvis/coder_applied`. At every start each kept change is compared with the file as it is now: a file that has the change is
  left alone; a file that was replaced (an update, a re-installed kit, a hand edit) gets the change back if every part of it still fits
  exactly (the replaced files go to `<config>/jarvis/coder/backups/reapply-*`), and a notification asks you to restart. If it does not fit,
  nothing of it is written and a notification lists it. To drop a change, remove it in the Coder card or delete its JSON file (putting the
  old file back by hand is undone at the next start); the files of JARVIS stay as they are. A fix everyone should have belongs in the project.
