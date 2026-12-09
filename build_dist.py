"""สร้างชุดติดตั้งสำหรับโรงพยาบาลอื่น → dist/anc_dashboard-<version>.zip

ใส่เฉพาะไฟล์กลาง ไม่มี .env / โลโก้และภาพพื้นหลังของ รพ.ผู้พัฒนา
"""

import os
import re
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["app.py", "cache.py", "check.py", "config.py", "db.py", "drill.py", "due.py", "listing.py", "manage.py", "metrics.py",
         "queries.py", "render.py", "risk27.py", "sti.py", "ogtt.py", "anemia.py", "privacy.py", "store.py", "hosxp_auth.py", "login_notify.py", "setup_check.py", "village_pcu.example.csv",
         "requirements.txt", ".env.example", "README.md", "INSTALL.md", "SECURITY.md", "CHANGELOG.md",
         "Dockerfile", ".dockerignore", "LICENSE", "NOTICE.md"]
DIRS = ["templates", "static"]
SKIP = {os.path.join("static", "img", "hospital_logo.png"), os.path.join("static", "img", "hero.jpg")}


def main():
    version = re.search(r'VERSION = "([^"]+)"', open(os.path.join(HERE, "app.py"), encoding="utf-8").read())[1]
    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", f"anc_dashboard-{version}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in FILES:
            z.write(os.path.join(HERE, f), f"anc_dashboard/{f}")
        for d in DIRS:
            for root, _, names in os.walk(os.path.join(HERE, d)):
                for n in sorted(names):
                    full = os.path.join(root, n)
                    rel = os.path.relpath(full, HERE)
                    if rel in SKIP or "__pycache__" in rel:
                        continue
                    z.write(full, "anc_dashboard/" + rel.replace(os.sep, "/"))
    print(out, os.path.getsize(out), "bytes")
    return out


if __name__ == "__main__":
    main()
