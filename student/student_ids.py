import re

from home.models import Students, Users


def next_student_id(course):
    """
    Next free student ID for a course: TTS + course code + running number,
    e.g. TTSMDIV0059, TTSATH0001. Each course has its own sequence.

    Only IDs whose suffix is 1-4 digits belong to the sequence. Older records
    have random 5-character suffixes (TTSMDIVFEA44, TTSMDIV99297) that must not
    be read as running numbers. Users are checked as well as students because the
    ID is also the login username, which must be unique.
    """
    code = ((course.course_code if course else "") or "GEN").strip().upper()
    prefix = f"TTS{code}"
    taken = {
        value.upper()
        for value in (
            *Students.objects.filter(student_id__istartswith=prefix).values_list("student_id", flat=True),
            *Users.objects.filter(username__istartswith=prefix).values_list("username", flat=True),
        )
    }
    pattern = re.compile(re.escape(prefix) + r"(\d{1,4})")
    used = [int(m.group(1)) for m in map(pattern.fullmatch, taken) if m]

    number = max(used, default=0) + 1
    while f"{prefix}{number:04d}" in taken:
        number += 1
    return f"{prefix}{number:04d}"
