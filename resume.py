"""Reads text from uploaded files and picks out details. Runs on your server only (no outside AI)."""
import re
import zipfile
from xml.etree import ElementTree

SKILLS = ["Java", "Python", "JavaScript", "TypeScript", "C++", "C#", ".NET", "PHP", "Ruby", "Golang",
          "Kotlin", "Swift", "React", "Angular", "Vue", "Node.js", "Django", "Flask", "Spring Boot",
          "Spring", "Hibernate", "Microservices", "REST API", "HTML", "CSS", "SQL", "MySQL",
          "PostgreSQL", "Oracle", "MongoDB", "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Jenkins",
          "DevOps", "Linux", "Git", "Selenium", "Manual Testing", "Automation Testing", "Power BI",
          "Tableau", "Excel", "SAP", "Salesforce", "Tally", "GST", "Accounting", "Recruitment",
          "Payroll", "HRMS", "Sales", "Business Development", "Digital Marketing", "SEO",
          "Customer Support", "BPO", "Data Analysis", "Machine Learning", "AutoCAD",
          "Project Management", "Android", "iOS"]
CITIES = ["Bengaluru", "Bangalore", "Hyderabad", "Chennai", "Mumbai", "Pune", "Delhi", "Noida",
          "Gurugram", "Gurgaon", "Kolkata", "Ahmedabad", "Kochi", "Coimbatore", "Jaipur", "Indore",
          "Nagpur", "Visakhapatnam", "Vijayawada", "Mysuru", "Mysore", "Chandigarh", "Lucknow",
          "Bhubaneswar", "Trivandrum", "Surat", "Vadodara", "Nashik", "Madurai", "Tirupati"]
NOT_NAMES = {"resume", "curriculum", "vitae", "profile", "summary", "objective", "contact", "email",
             "phone", "mobile", "address", "career", "professional", "experience", "developer",
             "engineer", "manager", "executive", "personal", "details", "skills", "education"}


def extract_text(path, ext):
    try:
        if ext == "txt":
            with open(path, encoding="utf-8", errors="ignore") as f:
                return f.read(100_000)
        if ext == "docx":
            out = []
            with zipfile.ZipFile(path) as z:
                parts = [n for n in z.namelist() if re.fullmatch(r"word/(header\d*|document)\.xml", n)]
                for name in sorted(parts, key=lambda n: "document" in n):
                    if z.getinfo(name).file_size > 5_000_000:
                        continue
                    for p in ElementTree.fromstring(z.read(name)).iter():
                        if p.tag.endswith("}p"):
                            out.append("".join((t.text or "") if t.tag.endswith("}t") else " "
                                               for t in p.iter() if t.tag.endswith(("}t", "}tab", "}br"))))
            return "\n".join(out)[:100_000]
        if ext == "pdf":
            from pypdf import PdfReader
            return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages[:15])[:100_000]
    except Exception:
        return ""
    return ""


def _first(pattern, text, group=1):
    m = re.search(pattern, text, re.I)
    return m.group(group).strip(" .,;|-") if m else ""


def _line(labels, text):
    m = re.search(rf"(?im)^[ \t•\-*]*(?:{labels})[ \t]*[:\-–][ \t]*(.+)$", text)
    return m.group(1).strip(" .,;|")[:200] if m else ""


def _skills(text, extra=()):
    found = []
    for s in [*SKILLS, *extra]:
        if re.search(rf"(?<![\w+#]){re.escape(s)}(?![\w+#])", text, re.I) and s.lower() not in (f.lower() for f in found):
            found.append(s)
    return ", ".join(found[:20])


def _city(text):
    hits = [(m.start(), c) for c in CITIES if (m := re.search(rf"\b{c}\b", text, re.I))]
    return min(hits)[1] if hits else ""


def parse_resume(text, extra_skills=()):
    d = {"name": _line("name|full name|candidate name", text),
         "email": _first(r"([\w.+-]+@[\w-]+(?:\.[\w-]+)+)", text)}
    if not d["name"]:
        for line in [x.strip() for x in text.splitlines() if x.strip()][:8]:
            words = re.split(r"\s+", re.split(r"[|,]", line)[0].strip())
            if (2 <= len(words) <= 4 or (len(words) == 1 and len(words[0]) > 3)) and \
                    all(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", w) for w in words) and \
                    not NOT_NAMES & {w.lower().strip(".") for w in words}:
                name = " ".join(words)
                d["name"] = name.title() if name.isupper() else name
                break
    phone = re.search(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)", text) or \
        re.search(r"(?<![\d-])\+\d{1,3}[\s-]?\d{3,5}[\s-]?\d{4,7}(?!\d)", text)
    d["phone"] = phone.group(0).strip() if phone else ""
    d["linkedin"] = _first(r"((?:https?://)?(?:\w+\.)?linkedin\.com/in/[\w\-%.]+)", text)
    d["skills"] = _skills(text, extra_skills)
    d["experience"] = (_first(r"(?<![\d.])(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)(?:\s+of)?(?:\s+\w+){0,3}?\s+experience", text)
                       or _first(r"experience\s*[:\-–]\s*(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)", text))
    d["location"] = _line("current location|location|city", text) or _city(text)
    d["company"] = _line("current company|current employer|company", text)
    d["current_ctc"] = _line("current ctc|current salary|ctc", text)
    d["expected_ctc"] = _line("expected ctc|expected salary|ectc", text)
    d["notice"] = _line("notice period|notice", text)
    return {k: v for k, v in d.items() if v}


def parse_jd(text):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    openings = _first(r"(?:openings|positions|vacanc\w+)\s*[:\-–]\s*(\d{1,3})", text)
    d = {"client": _line("client|client name|company|company name", text),
         "title": _line("job title|position|role|designation|title", text) or (lines[0][:120] if lines else ""),
         "location": _line("job location|work location|location", text) or _city(text),
         "experience": _line("experience required|required experience|experience", text)
         or _first(r"(\d{1,2}\s*(?:-|–|to)\s*\d{1,2}\s*(?:years?|yrs?))", text),
         "budget": _line("budget|salary|ctc|package", text),
         "openings": openings,
         "skills": _skills(text),
         "description": text.strip()[:20000]}
    return {k: v for k, v in d.items() if v}
