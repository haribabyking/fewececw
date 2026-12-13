TALENTDESK - how to put your website online (PythonAnywhere)
=============================================================
1. Make an account at https://www.pythonanywhere.com
   Your website address will be  https://YOURUSERNAME.pythonanywhere.com
2. Open the "Files" tab and upload talentdesk.zip
3. Open the "Consoles" tab, start a Bash console, and run:
       unzip talentdesk.zip
4. Open the "Web" tab > Add a new web app > Manual configuration >
   pick the newest Python version offered.
5. On the Web tab, click the "WSGI configuration file" link. Delete everything
   in it, paste the 3 lines below (change YOURUSERNAME), and Save:

       import sys
       sys.path.insert(0, "/home/YOURUSERNAME/talentdesk")
       from app import app as application

6. Press the green "Reload" button.
7. Open your website. It asks for a setup code: in the "Files" tab open
   talentdesk/data/setup_code.txt, copy the code, and create the Admin login.
8. Admin > Team > add each employee. They choose their own password at first sign in.
9. On the Web tab, turn on "Force HTTPS".

Look after it
-------------
- A free site expires after 1 month unless you renew it on the Web tab
  (PythonAnywhere shows the date). Set a monthly reminder.
- Free storage is 512 MB. Move to a paid plan before it fills up.
- Admin > Home > "Download full backup" every week. Keep it somewhere safe.
- If a PDF's text is not searchable, run in a Bash console:
      pip install --user pypdf
  (scanned image resumes are never searchable).
- Tell candidates you are storing their details, and delete a profile if asked.

Restore a backup
----------------
Unzip it into the talentdesk/data folder (talentdesk.db and uploads/),
then press Reload.

Run on your own Windows computer
--------------------------------
Extract the zip, open the talentdesk folder and double-click  start.bat
(Mac/Linux: pip install -r requirements.txt ; python3 app.py)

Updating from the first version
-------------------------------
Download a backup first. Replace the program files with the new ones but
KEEP your "data" folder. Old profiles and logins carry over.

Who can do what
---------------
Employee: upload a resume (form fills itself), add/search candidates, change
          status (not "Joined"), edit own profiles until Joined, see own
          earnings only, edit own details and photo.
Admin:    everything, including: mark Joined, set the amount per JD, change or
          pay earnings, team profiles, JDs, documents, security log, backup.

Money rule
----------
Set "Employee amount per joining" on the JD. When you mark a candidate Joined,
that amount is credited to the employee who added the profile.

Security
--------
Hashed passwords, 5-try lockout, sign out after 30 idle minutes, setup code,
role checks, activity log. Turn on "Force HTTPS" online. The database and files
are not encrypted on disk, so protect your hosting account with a strong
password and keep backups private.
