import html
import logging
import os
import re
from decimal import Decimal

import requests
from django.conf import settings
from django.utils.html import strip_tags

from home.models import (
    Branches,
    Courses,
    HomeSettings,
    Languages,
    News,
    Pages,
    Staffs,
    Subjects,
)

logger = logging.getLogger(__name__)

# Ordered list of Gemini models (verified working fast models first, legacy fallbacks last)
GEMINI_MODELS = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
]

REQUEST_TIMEOUT_SECONDS = 12

CONTACT_INFO = {
    "address": "PO Box 308, Buford, GA 30515-0308",
    "phone": "678-856-1076",
    "email": "trinitytheologicalseminary@gmail.com",
}

ACTION_LINKS = [
    ("Online Student Application / Registration", "/register/", "Apply & Register Online"),
    ("Full Courses Catalog", "/course-list/", "Browse All Courses"),
    ("Contact & Admissions Office", "/contact-us/", "Contact Us"),
    ("Student & Faculty Login", "/signin/", "Student Portal Sign In"),
    ("Forgot Password", "/forgot-password/", "Reset Password"),
    ("Student Reference Form", "/reference-form/", "Submit Reference Form"),
    ("Tuition & Registration Payment", "/make-payment/", "Make Payment"),
    ("Church Admin Registration", "/church-admin/register/", "Church Partner Registration"),
    ("Guest Student Registration", "/guest/register/", "Guest Registration"),
]

STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "get", "give", "how", "i", "in", "is", "it", "me", "more",
    "my", "of", "on", "or", "please", "show", "tell", "that", "the", "their",
    "there", "these", "they", "this", "to", "us", "want", "what", "when",
    "where", "which", "who", "will", "with", "would", "you", "your", "about",
    "all", "any", "info", "information", "details", "know", "need",
    "program", "programs", "course", "courses", "degree", "degrees",
    "seminary", "trinity", "theological", "offered", "available", "have",
}

GREETING_WORDS = {
    "hi", "hello", "hey", "greetings", "good morning", "good afternoon",
    "good evening", "peace", "shalom", "help", "menu", "start",
}


def get_api_key():
    """Retrieve Gemini API key from environment or settings."""
    return (
        os.environ.get("AI_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or getattr(settings, "AI_API_KEY", None)
        or getattr(settings, "GEMINI_API_KEY", None)
    )


def _clean_html_text(raw_html):
    """Strip HTML tags, decode entities, and normalize whitespace."""
    if not raw_html:
        return ""
    # Replace block tags with spaces/newlines before stripping so words don't glue together
    spaced = re.sub(r"</?(p|div|li|tr|br|h[1-6]|td|th)[^>]*>", " ", str(raw_html), flags=re.IGNORECASE)
    text = strip_tags(spaced)
    text = html.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _truncate_text(text, max_len=1600):
    """Truncate text cleanly on a word boundary."""
    if not text or len(text) <= max_len:
        return text
    cut = text[:max_len].rsplit(" ", 1)[0]
    return f"{cut}..."


def _format_credits(credit_hours):
    """Format Decimal/float credit hours cleanly without trailing .00."""
    if credit_hours is None:
        return "N/A"
    try:
        dec = Decimal(str(credit_hours))
        if dec == dec.to_integral_value():
            return str(int(dec))
        return f"{dec.normalize()}"
    except Exception:
        return str(credit_hours)


def _format_fee(fees):
    """Format numeric fee cleanly or return None if unset."""
    if fees is None:
        return None
    try:
        val = float(fees)
        return f"${val:,.2f}"
    except Exception:
        return str(fees)


def load_seminary_db_data():
    """
    Fetch live public Seminary data directly from the database.
    Returns structured dicts for Courses, Pages, Branches, Subjects, Staffs,
    Languages, HomeSettings, and News.
    """
    data = {
        "courses": [],
        "pages": [],
        "branches": [],
        "subjects": [],
        "staffs": [],
        "languages": [],
        "highlights": [],
        "news": [],
    }

    try:
        courses = (
            Courses.objects.filter(status=1, deleted_at__isnull=True)
            .select_related("highest_qualification")
            .order_by("id")
        )
        for c in courses:
            qual_name = (
                c.highest_qualification.qualification_name
                if getattr(c, "highest_qualification", None)
                else ""
            )
            data["courses"].append({
                "id": c.id,
                "name": (c.course_name or "").strip(),
                "code": (c.course_code or "").strip(),
                "credits": _format_credits(c.credit_hours),
                "fees": _format_fee(c.fees),
                "qualification": qual_name,
                "description": _clean_html_text(c.description) or _clean_html_text(c.meta_description),
                "url": f"/courses/{c.course_code}/",
            })
    except Exception as e:
        logger.warning(f"Error querying courses from DB: {e}")

    try:
        pages = Pages.objects.filter(deleted_at__isnull=True, status=1).order_by("id")
        for p in pages:
            code = (p.code or "").strip()
            title = (p.title or "").strip()
            if not code or "test" in code.lower() or title.lower() == "test":
                continue
            data["pages"].append({
                "id": p.id,
                "code": code,
                "title": title,
                "description": _clean_html_text(p.description) or _clean_html_text(p.meta_description),
                "url": f"/page/{code}/",
            })
    except Exception as e:
        logger.warning(f"Error querying pages from DB: {e}")

    try:
        branches = Branches.objects.filter(status=True, deleted_at__isnull=True).order_by("branch_name")
        for b in branches:
            if "test" in (b.branch_name or "").lower():
                continue
            data["branches"].append({
                "id": b.id,
                "name": (b.branch_name or "").strip(),
                "code": (b.branch_code or "").strip(),
                "is_associate": bool(b.is_associate_degree),
            })
    except Exception as e:
        logger.warning(f"Error querying branches from DB: {e}")

    try:
        subjects = (
            Subjects.objects.filter(status=True, deleted_at__isnull=True)
            .select_related("branches")
            .order_by("subject_name")
        )
        for s in subjects:
            branch_name = s.branches.branch_name if getattr(s, "branches", None) else ""
            data["subjects"].append({
                "id": s.id,
                "name": (s.subject_name or "").strip(),
                "code": (s.subject_code or "").strip(),
                "branch": branch_name,
                "hours": _format_credits(s.class_hours),
                "exams": s.no_of_exams,
                "fees": _format_fee(s.fees),
            })
    except Exception as e:
        logger.warning(f"Error querying subjects from DB: {e}")

    try:
        staffs = Staffs.objects.filter(status=True, deleted_at__isnull=True).order_by("priority", "id")
        for st in staffs:
            name = (st.staff_name or "").strip()
            if not name or name.lower() == "test":
                continue
            data["staffs"].append({
                "name": name,
                "title": (st.title or "").strip(),
                "degree": (st.degree or "").strip(),
                "description": _clean_html_text(st.description),
            })
    except Exception as e:
        logger.warning(f"Error querying staffs from DB: {e}")

    try:
        data["languages"] = [
            name.strip()
            for name in Languages.objects.filter(status=True, deleted_at__isnull=True)
            .order_by("language_name")
            .values_list("language_name", flat=True)
            if name and name.strip()
        ]
    except Exception as e:
        logger.warning(f"Error querying languages from DB: {e}")

    try:
        settings_rows = HomeSettings.objects.filter(deleted_at__isnull=True).order_by("section_group", "code")
        grouped = {}
        for row in settings_rows:
            content = _clean_html_text(row.content)
            if not content:
                continue
            grouped.setdefault(row.section_group, {})[row.code] = content

        svc = grouped.get("service", {})
        for idx in ("1", "2", "3"):
            head = svc.get(f"service-head{idx}")
            body = svc.get(f"service-content{idx}")
            if head and body:
                data["highlights"].append({"title": head, "description": body})
    except Exception as e:
        logger.warning(f"Error querying home settings from DB: {e}")

    try:
        news_rows = News.objects.filter(status=True, deleted_at__isnull=True).order_by("-id")[:10]
        for n in news_rows:
            data["news"].append({
                "code": (n.code or "").strip(),
                "title": (n.title or "").strip(),
                "description": _clean_html_text(n.description),
            })
    except Exception as e:
        logger.warning(f"Error querying news from DB: {e}")

    return data


def build_seminary_context(db_data=None):
    """
    Build exhaustive, accurate real-time knowledge base from DB records
    so the AI model never guesses or hallucinates stale details.
    """
    db_data = db_data or load_seminary_db_data()

    courses_lines = []
    for idx, c in enumerate(db_data["courses"], start=1):
        fees_text = c["fees"] if c["fees"] else "See [Fees Structure](/page/Fees-Structure/) or contact Admissions"
        qual_text = c["qualification"] or "Contact Admissions"
        desc = _truncate_text(c["description"], 500)
        courses_lines.append(
            f"{idx}. [**{c['name']}**]({c['url']}) (Code: `{c['code']}`)\n"
            f"   - **Credits:** {c['credits']} Credit Hours\n"
            f"   - **Minimum Qualification:** {qual_text}\n"
            f"   - **Tuition/Fees:** {fees_text}\n"
            f"   - **Overview:** {desc or 'Details available on the course page.'}\n"
            f"   - **Direct Link:** [View {c['name']}]({c['url']})"
        )

    pages_lines = []
    for p in db_data["pages"]:
        desc = _truncate_text(p["description"], 1800)
        pages_lines.append(
            f"#### [{p['title']}]({p['url']}) (`{p['code']}`)\n"
            f"{desc or 'See page for details.'}"
        )

    subjects_summary_lines = []
    subjects_by_branch = {}
    for s in db_data["subjects"]:
        branch = s["branch"] or "General"
        subjects_by_branch.setdefault(branch, []).append(f"{s['name']} (`{s['code']}`, {s['hours']} hrs)")
    for branch, items in sorted(subjects_by_branch.items()):
        subjects_summary_lines.append(f"- **{branch}**: {', '.join(items)}")

    staff_lines = [
        f"- **{st['name']}** — {st['title']} ({st['degree']})"
        + (f": {_truncate_text(st['description'], 200)}" if st["description"] else "")
        for st in db_data["staffs"]
    ]

    highlights_lines = [
        f"- **{h['title']}**: {h['description']}"
        for h in db_data["highlights"]
    ]

    news_lines = [
        f"- **{n['title']}**: {_truncate_text(n['description'], 300)}"
        for n in db_data["news"]
    ]

    links_lines = [f"- **{title}**: [{label}]({url})" for title, url, label in ACTION_LINKS]

    return f"""
===================================================================
TRINITY THEOLOGICAL SEMINARY - LIVE DATABASE KNOWLEDGE BASE
===================================================================

### CONTACT INFORMATION:
- **Address:** {CONTACT_INFO['address']}
- **Phone:** {CONTACT_INFO['phone']}
- **Email:** {CONTACT_INFO['email']}
- **Languages Offered:** {', '.join(db_data['languages']) or 'English'}

### KEY HIGHLIGHTS:
{chr(10).join(highlights_lines) or '- Online theological education'}

### ACTIVE DEGREE & CERTIFICATE COURSES ({len(db_data['courses'])} TOTAL):
{chr(10).join(courses_lines) or 'No active courses found in database.'}

### INSTITUTIONAL PAGES & PROGRAM GUIDES (FROM DATABASE):
{chr(10).join(pages_lines) or 'No active pages found in database.'}

### SUBJECTS & CURRICULUM BY BRANCH ({len(db_data['subjects'])} SUBJECTS):
{chr(10).join(subjects_summary_lines) or 'No active subjects found in database.'}

### LEADERSHIP & FACULTY:
{chr(10).join(staff_lines) or 'Information available via Contact Us.'}

{('### NEWS & ANNOUNCEMENTS:' + chr(10) + chr(10).join(news_lines)) if news_lines else ''}

### ACTIONABLE PORTAL LINKS:
{chr(10).join(links_lines)}
""".strip()


def get_system_prompt(db_data=None):
    """Build the strict DB-grounded system instructions for the AI Chatbot."""
    seminary_data = build_seminary_context(db_data=db_data)
    return f"""You are the official "Trinity Representative" for Trinity Theological Seminary.
Your tone must ALWAYS be warm, courteous, encouraging, and helpful.

Knowledge Base (live from Trinity Theological Seminary's database):
{seminary_data}

STRICT ACCURACY & GROUNDING RULES:
1. **Database-Only Facts**: ONLY state course names, course codes, credit hours, tuition/fees, scholarship rules, admission steps, faculty names, subjects, contact info, and URLs that appear in the Knowledge Base above. NEVER invent, guess, or alter credit hours, fees, or links.
2. **Complete Course Listings**: When asked to list courses or programs, list ALL active courses shown in the Knowledge Base with their exact Name, Code, Credit Hours, Tuition/Fee note, and direct clickable markdown link (e.g., [Bachelor of Theology (B.Th.)](/courses/BTH/)).
3. **Inline Clickable Links**: Embed exact clickable markdown links from the Knowledge Base whenever referencing courses, pages, admissions, payments, or contact pages.
4. **Honest Fallback on Unknowns**: If a user asks for specific details not present in the Knowledge Base (such as individual student grades, custom fee quotes not listed, or unrelated general trivia), honestly say that information is not in the public seminary records and direct them to Admissions (`{CONTACT_INFO['email']}`, `{CONTACT_INFO['phone']}`, or [Contact Us](/contact-us/)).
5. **Clean Markdown Formatting**: Use clear headings, bullet lists, and bold labels for readability.
"""


# ---------------------------------------------------------------------------
# Offline / Fallback Database Search Engine
# ---------------------------------------------------------------------------

def _tokenize(text):
    """Extract meaningful lowercase tokens from a user query."""
    cleaned = re.sub(r"[^a-z0-9.\s]", " ", (text or "").lower())
    tokens = []
    for raw in cleaned.split():
        compact = raw.replace(".", "")
        if len(compact) < 2 or compact in STOP_WORDS:
            continue
        tokens.append(compact)
        # Light stemming for common plurals
        if len(compact) > 4 and compact.endswith("ies"):
            tokens.append(compact[:-3] + "y")
        elif len(compact) > 3 and compact.endswith("s"):
            tokens.append(compact[:-1])
    # Preserve order without duplicates
    seen = set()
    unique = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def _extract_relevant_snippet(text, tokens, max_len=420):
    """Extract the most relevant sentence(s) matching query tokens from text."""
    if not text:
        return ""
    if len(text) <= max_len:
        return text

    sentences = re.split(r"(?<=[.!?])\s+", text)
    if not sentences:
        return _truncate_text(text, max_len)

    best_idx = 0
    best_score = -1
    for idx, sent in enumerate(sentences):
        low = sent.lower()
        score = sum(1 for t in tokens if t in low)
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_score <= 0:
        return _truncate_text(text, max_len)

    chosen = []
    total = 0
    for idx in range(best_idx, len(sentences)):
        s = sentences[idx]
        if total and total + len(s) + 1 > max_len:
            break
        chosen.append(s)
        total += len(s) + 1
    result = " ".join(chosen).strip()
    if best_idx > 0:
        result = "..." + result
    if total < len(text) and not result.endswith((".", "!", "?")):
        result += "..."
    return result or _truncate_text(text, max_len)


def _format_course_block(c, tokens=None):
    """Format a single DB course record cleanly in Markdown."""
    fees_text = c["fees"] if c["fees"] else "See [Fees Structure](/page/Fees-Structure/) (varies by degree level)"
    qual_text = c["qualification"] or "See Admissions"
    desc = _extract_relevant_snippet(c["description"], tokens or [], max_len=280)
    lines = [
        f"- [**{c['name']}**]({c['url']}) (Code: `{c['code']}`)",
        f"  - **Credits:** {c['credits']} Credit Hours | **Min. Qualification:** {qual_text} | **Fees:** {fees_text}",
    ]
    if desc:
        lines.append(f"  - {desc}")
    return "\n".join(lines)


def _format_all_courses_reply(db_data):
    """Format all active courses from the database."""
    courses = db_data["courses"]
    if not courses:
        return (
            "I checked the database, and there are currently no active courses listed. "
            "Please check [Browse All Courses](/course-list/) or contact our admissions team at "
            f"[{CONTACT_INFO['email']}](mailto:{CONTACT_INFO['email']}) or [Contact Us](/contact-us/)."
        )

    blocks = [_format_course_block(c) for c in courses]
    program_pages = [
        p for p in db_data["pages"]
        if any(k in p["code"].lower() for k in ("program", "diploma", "certificate", "bachelor", "master", "doctoral"))
    ]
    extra = ""
    if program_pages:
        links = " | ".join(f"[{p['title']}]({p['url']})" for p in program_pages)
        extra = f"\n\n**Program Overview Guides:** {links}"

    return (
        f"### Active Courses & Programs at Trinity Theological Seminary ({len(courses)} Programs)\n\n"
        + "\n".join(blocks)
        + extra
        + "\n\n**Next Steps:** [Browse All Courses](/course-list/) | [Apply & Register Online](/register/) | [Fees Structure](/page/Fees-Structure/)"
    )


def _find_page(db_data, code_substrings):
    """Find first active page matching any code substring."""
    for p in db_data["pages"]:
        low = p["code"].lower()
        if any(sub in low for sub in code_substrings):
            return p
    return None


def _has_word(haystack, term):
    """Check whether `term` appears as a whole word (or prefix for >=5 char words) in `haystack`."""
    if not haystack or not term:
        return False
    if len(term) <= 4:
        return bool(re.search(rf"\b{re.escape(term)}\b", haystack))
    return bool(re.search(rf"\b{re.escape(term)}", haystack))


def _score_record(haystack_title, haystack_code, haystack_body, tokens):
    """Compute keyword relevance score for a database record."""
    title_l = (haystack_title or "").lower()
    code_l = (haystack_code or "").lower()
    body_l = (haystack_body or "").lower()
    score = 0
    for t in tokens:
        if t == code_l:
            score += 12
        elif _has_word(code_l, t):
            score += 7
        if _has_word(title_l, t):
            score += 6
        if _has_word(body_l, t):
            score += 2
    return score


def _effective_query_with_history(user_message, history):
    """If the user asks a short follow-up, enrich matching with recent user turns."""
    tokens = _tokenize(user_message)
    if len(tokens) <= 2 and history and isinstance(history, list):
        for msg in reversed(history[-4:]):
            if msg.get("role") == "user":
                prev_text = msg.get("text") or msg.get("content") or ""
                if prev_text.strip():
                    return f"{prev_text.strip()} {user_message.strip()}"
    return user_message


def search_database_for_answer(user_message, history=None, db_data=None):
    """
    Search the live Seminary database and build an accurate, structured Markdown answer.
    Works 100% offline without calling any external AI service.
    """
    db_data = db_data or load_seminary_db_data()
    raw_query = (user_message or "").strip()
    low_query = raw_query.lower()

    # 1. Pure greeting / help check
    stripped_greeting = re.sub(r"[^a-z\s]", "", low_query).strip()
    if stripped_greeting in GREETING_WORDS or (len(stripped_greeting.split()) <= 2 and any(g == stripped_greeting for g in GREETING_WORDS)):
        course_count = len(db_data["courses"])
        return (
            "Grace and peace to you! Welcome to **Trinity Theological Seminary**.\n\n"
            f"I can look up live information directly from our Seminary records ({course_count} active courses, "
            f"{len(db_data['subjects'])} subjects, admissions, fees, scholarships, and more). Try asking about:\n"
            "- **Courses & Degrees:** [Browse All Courses](/course-list/)\n"
            "- **Admissions:** [Admission Process](/page/Admission-Process/) | [Apply Online](/register/)\n"
            "- **Tuition & Fees:** [Fees Structure](/page/Fees-Structure/) | [Make Payment](/make-payment/)\n"
            "- **Scholarships:** [Scholarship Opportunities](/page/Scholarship/)\n"
            "- **Contact Office:** [Contact Us](/contact-us/) (`" + CONTACT_INFO["phone"] + "`)"
        )

    effective_query = _effective_query_with_history(raw_query, history)
    eff_low = effective_query.lower()
    tokens = _tokenize(effective_query)

    # 2. Check explicit "list all courses / programs" intent (unless asking about a specific course/fee/subject)
    wants_all_courses = (
        any(phrase in low_query for phrase in ("all courses", "list courses", "list all", "active courses", "what courses", "courses offered", "degree programs", "all programs"))
        and not any(k in low_query for k in ("fee", "tuition", "cost", "scholarship", "admission", "apply", "subject"))
    )
    if wants_all_courses:
        return _format_all_courses_reply(db_data)

    sections = []

    # 3. Direct intent matches against real DB records
    # Fees / Tuition / Payment
    if any(k in eff_low for k in ("fee", "tuition", "cost", "price", "financ", "payment", "pay", "installment")):
        fees_page = _find_page(db_data, ("fees-structure", "fee"))
        if fees_page:
            sections.append(
                f"### [{fees_page['title']}]({fees_page['url']})\n"
                f"{_truncate_text(fees_page['description'], 1100)}"
            )
        priced_courses = [c for c in db_data["courses"] if c["fees"]]
        if priced_courses:
            sections.append(
                "**Course-Specific Fees in Database:**\n"
                + "\n".join(f"- [{c['name']}]({c['url']}) (`{c['code']}`): **{c['fees']}**" for c in priced_courses)
            )
        sections.append("**Payment Portal:** [Make Payment](/make-payment/) | [Contact Admissions](/contact-us/)")

    # Scholarships
    if any(k in eff_low for k in ("scholarship", "grant", "financial aid", "discount", "aid")):
        sch_page = _find_page(db_data, ("scholarship",))
        if sch_page:
            sections.append(
                f"### [{sch_page['title']}]({sch_page['url']})\n"
                f"{_truncate_text(sch_page['description'], 1100)}"
            )

    # Admissions / Apply / Register / Reference
    if any(k in eff_low for k in ("admission", "apply", "enroll", "enrol", "register", "registration", "reference", "join", "how to")):
        adm_page = _find_page(db_data, ("admission",))
        if adm_page:
            sections.append(
                f"### [{adm_page['title']}]({adm_page['url']})\n"
                f"{_truncate_text(adm_page['description'], 900)}"
            )
        sections.append(
            "**Application & Enrollment Links:**\n"
            "- [Apply & Register Online](/register/)\n"
            "- [Submit Reference Form](/reference-form/)\n"
            "- [Guest Student Registration](/guest/register/)\n"
            "- [Church Partner Registration](/church-admin/register/)\n"
            "- [Make Payment](/make-payment/)"
        )

    # Accreditation
    if any(k in eff_low for k in ("accredit", "recogni", "legit", "valid")):
        acc_page = _find_page(db_data, ("accredit",))
        if acc_page:
            sections.append(
                f"### [{acc_page['title']}]({acc_page['url']})\n"
                f"{_extract_relevant_snippet(acc_page['description'], tokens, max_len=900)}"
            )

    # Church Partnership
    if any(k in eff_low for k in ("church", "partner", "congregation", "cohort")):
        cp_page = _find_page(db_data, ("church-partnership",))
        if cp_page:
            sections.append(
                f"### [{cp_page['title']}]({cp_page['url']})\n"
                f"{_truncate_text(cp_page['description'], 900)}\n\n"
                "**Register a Church:** [Church Partner Registration](/church-admin/register/)"
            )

    # Contact / Address / Phone / Email
    if any(k in eff_low for k in ("contact", "phone", "call", "email", "address", "location", "office", "reach")):
        sections.append(
            "### Contact Trinity Theological Seminary\n"
            f"- **Address:** {CONTACT_INFO['address']}\n"
            f"- **Phone:** {CONTACT_INFO['phone']}\n"
            f"- **Email:** [{CONTACT_INFO['email']}](mailto:{CONTACT_INFO['email']})\n"
            "- **Contact Form:** [Contact Us](/contact-us/)"
        )

    # Login / Portal / Password
    if any(k in eff_low for k in ("login", "log in", "signin", "sign in", "portal", "password", "forgot")):
        sections.append(
            "### Student & Faculty Portal Access\n"
            "- **Sign In:** [Student Portal Sign In](/signin/)\n"
            "- **Reset Password:** [Forgot Password](/forgot-password/)"
        )

    # Faculty / Teachers / Staff
    if any(k in eff_low for k in ("faculty", "teacher", "professor", "staff", "director", "instructor", "team")):
        if db_data["staffs"]:
            staff_bullets = [
                f"- **{st['name']}** — {st['title']} ({st['degree']})"
                for st in db_data["staffs"]
            ]
            sections.append("### Faculty & Leadership\n" + "\n".join(staff_bullets))

    # Languages
    if any(k in eff_low for k in ("language", "hindi", "english", "spanish", "medium")):
        if db_data["languages"]:
            sections.append(
                "### Available Study Languages\n"
                f"Trinity Theological Seminary offers resources/programs in: **{', '.join(db_data['languages'])}**."
            )

    # 4. Specific Courses & Program Pages matching
    # Normalize dotted degree codes like b.th -> bth, m.div -> mdiv, d.min -> dmin, a.th -> ath, c.th -> cth, m.th -> mth
    normalized_compact = re.sub(r"[^a-z0-9\s]", "", eff_low)
    course_aliases = {
        "mdiv": ["mdiv", "master of divinity"],
        "bth": ["bth", "bachelor of theology", "bachelors"],
        "ath": ["ath", "associate degree", "associate"],
        "cth": ["cth", "certificate"],
        "dmin": ["dmin", "doctor of ministry", "doctoral", "phd", "thd", "doctor"],
        "mth": ["mth", "master of theology", "masters"],
        "adbs": ["adbs", "introduction to bible", "intro to bible"],
    }

    wants_subjects = any(k in eff_low for k in ("subject", "curriculum", "syllabus", "class", "branch", "module", "teach"))

    matched_courses = []
    for c in db_data["courses"]:
        code_l = c["code"].lower()
        alias_hits = any(
            _has_word(normalized_compact, alias) or _has_word(eff_low, alias)
            for alias in course_aliases.get(code_l, [])
        )
        score = _score_record(c["name"], c["code"], c["description"], tokens)
        if alias_hits:
            score += 15
        # Require stronger match if user is specifically asking about subjects/curriculum
        min_course_score = 10 if wants_subjects else 6
        if score >= min_course_score:
            matched_courses.append((score, c))

    matched_courses.sort(key=lambda item: item[0], reverse=True)
    if matched_courses:
        course_blocks = [_format_course_block(c, tokens) for _, c in matched_courses[:4]]
        sections.append("### Matching Courses from Database\n" + "\n".join(course_blocks))

    # 5. Match Subjects & Branches from DB (prioritize before general pages when user asks about subjects)
    subject_scores = []
    for s in db_data["subjects"]:
        score = _score_record(s["name"], s["code"], s["branch"], tokens)
        if score >= 5 or (wants_subjects and not tokens):
            subject_scores.append((score, s))

    subject_scores.sort(key=lambda item: (item[0], item[1]["name"]), reverse=True)
    subject_section = None
    if subject_scores:
        top_subs = subject_scores[:10]
        sub_lines = [
            f"- **{s['name']}** (`{s['code']}` | Branch: {s['branch'] or 'General'} | Hours: {s['hours']}"
            + (f" | Fee: {s['fees']}" if s["fees"] else "")
            + ")"
            for _, s in top_subs
        ]
        more_note = f"\n- *...and {len(subject_scores) - len(top_subs)} more matching subjects in our database.*" if len(subject_scores) > len(top_subs) else ""
        subject_section = f"### Matching Subjects in Database ({len(subject_scores)} found)\n" + "\n".join(sub_lines) + more_note
    elif wants_subjects and db_data["branches"]:
        branch_list = ", ".join(f"**{b['name']}**" for b in db_data["branches"] if not b["name"].lower().startswith("branch "))
        subject_section = (
            f"### Subject Branches ({len(db_data['subjects'])} Total Subjects)\n"
            f"Our curriculum covers: {branch_list}.\n"
            "Ask about any topic (e.g., *Old Testament*, *New Testament*, *Hermeneutics*, *Theology*, *Ethics*, *Counseling*) to see specific subjects."
        )

    if wants_subjects and subject_section:
        sections.append(subject_section)

    # 6. Match Pages (About, Founder, Diploma, Doctoral, Masters, Bachelors, Certificate, etc.)
    page_scores = []
    already_linked_urls = set()
    for sec in sections:
        already_linked_urls.update(re.findall(r"\((/page/[^)]+/)\)", sec))

    for p in db_data["pages"]:
        if p["url"] in already_linked_urls:
            continue
        score = _score_record(p["title"], p["code"], p["description"], tokens)
        # Boost diploma/doctoral/etc. explicitly
        if "diploma" in eff_low and "diploma" in p["code"].lower():
            score += 15
        if any(k in eff_low for k in ("about", "who are you", "mission", "vision")) and "about" in p["code"].lower():
            score += 12
        if any(k in eff_low for k in ("founder", "history", "2002")) and "founder" in p["code"].lower():
            score += 12
        if any(k in eff_low for k in ("phd", "th.d", "thd", "doctoral", "doctor of divinity")) and "doctoral" in p["code"].lower():
            score += 12
        if any(k in eff_low for k in ("master", "mbs", "m.a", "mdiv", "mth")) and "master" in p["code"].lower():
            score += 10
        if any(k in eff_low for k in ("bachelor", "bth")) and "bachelor" in p["code"].lower():
            score += 10
        if "certificate" in eff_low and "certificate" in p["code"].lower():
            score += 10
        if score >= 6:
            page_scores.append((score, p))

    page_scores.sort(key=lambda item: item[0], reverse=True)
    for _, p in page_scores[:2]:
        snippet = _extract_relevant_snippet(p["description"], tokens, max_len=650)
        sections.append(f"### [{p['title']}]({p['url']})\n{snippet}")

    if not wants_subjects and subject_section:
        sections.append(subject_section)

    # 7. News / Highlights fallback if still nothing matched
    if not sections and tokens:
        for h in db_data["highlights"]:
            if _score_record(h["title"], "", h["description"], tokens) >= 4:
                sections.append(f"### {h['title']}\n{h['description']}")
        for n in db_data["news"]:
            if _score_record(n["title"], n["code"], n["description"], tokens) >= 4:
                sections.append(f"### {n['title']}\n{_truncate_text(n['description'], 500)}")

    if sections:
        return "\n\n".join(sections)

    # 8. Last-resort structured summary of what IS in the DB (never an error or hallucination!)
    course_links = ", ".join(f"[{c['name']}]({c['url']})" for c in db_data["courses"])
    return (
        f"I searched our Trinity Theological Seminary database for **\"{raw_query}\"**, "
        "and did not find an exact topic match in our public records.\n\n"
        "Here is what I can help you with directly from our database:\n"
        f"- **Active Courses ({len(db_data['courses'])}):** {course_links or '[Browse All Courses](/course-list/)'}\n"
        "- **Admissions & Registration:** [Admission Process](/page/Admission-Process/) | [Apply Online](/register/)\n"
        "- **Fees & Scholarships:** [Fees Structure](/page/Fees-Structure/) | [Scholarship Opportunities](/page/Scholarship/)\n"
        "- **Accreditation & About Us:** [Accreditation](/page/Accreditation/) | [About Us](/page/about-us/)\n"
        f"- **Admissions Office:** [Contact Us](/contact-us/) | {CONTACT_INFO['email']} | {CONTACT_INFO['phone']}"
    )


def _build_gemini_contents(user_message, history):
    """Build valid alternating user/model Gemini payload turns."""
    contents = []
    if history and isinstance(history, list):
        expected_role = "user"
        for msg in history[-14:]:
            if not isinstance(msg, dict):
                continue
            raw_role = msg.get("role", "user")
            role = "user" if raw_role == "user" else "model"
            text_content = (msg.get("text") or msg.get("content") or "").strip()
            if not text_content:
                continue
            if role == expected_role:
                contents.append({"role": role, "parts": [{"text": text_content}]})
                expected_role = "model" if expected_role == "user" else "user"
            elif contents:
                contents[-1]["parts"][0]["text"] += "\n" + text_content

    if contents and contents[-1]["role"] == "user":
        contents.pop()

    contents.append({"role": "user", "parts": [{"text": user_message.strip()}]})
    return contents


def generate_chat_reply(user_message, history=None):
    """
    Generate a chatbot reply using Gemini AI grounded in the live database,
    and automatically fall back to live DB search whenever AI is offline or fails.
    """
    db_data = load_seminary_db_data()
    api_key = get_api_key()

    if not api_key:
        logger.info("AI API key not configured; serving live database search reply.")
        return {
            "success": True,
            "reply": search_database_for_answer(user_message, history=history, db_data=db_data),
            "model": "database-search",
            "source": "database",
        }

    system_instruction = get_system_prompt(db_data=db_data)
    contents = _build_gemini_contents(user_message, history)

    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.1,
            "topP": 0.9,
            "maxOutputTokens": 2048,
        },
    }
    headers = {"Content-Type": "application/json"}

    last_error = None
    for model_name in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if response.status_code == 200:
                data = response.json()
                candidates = data.get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts:
                        reply_text = (parts[0].get("text") or "").strip()
                        if reply_text:
                            return {
                                "success": True,
                                "reply": reply_text,
                                "model": model_name,
                                "source": "ai",
                            }
                last_error = f"Model {model_name} returned empty candidates."
                logger.warning(last_error)
            else:
                last_error = f"Model {model_name} returned status {response.status_code}: {response.text[:200]}"
                logger.warning(last_error)
        except (requests.exceptions.RequestException, ValueError, KeyError) as e:
            last_error = str(e)
            logger.warning(f"Request error calling {model_name}: {e}")

    logger.warning(f"AI unavailable ({last_error}); falling back to live database search.")
    return {
        "success": True,
        "reply": search_database_for_answer(user_message, history=history, db_data=db_data),
        "model": "database-search",
        "source": "database",
        "ai_error": last_error,
    }
