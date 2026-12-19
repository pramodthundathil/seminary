"""Answer sheets: saving one or all marks over AJAX."""
import json

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from home import tests_installments
from home.models import (
    AssignmentAnswers, AssignmentQuestions, Assignments, Branches, DescriptiveAnswers, DescriptiveQuestions, Exams,
    StudentsAssignment, StudentsExams, Subjects,
)


class AnswerMarksTests(TestCase):
    def setUp(self):
        tests_installments.InstallmentFlowTests.setUp(self)
        by = {"created_by": self.admin, "updated_by": self.admin}
        branch = Branches.objects.create(branch_name="Main", branch_code="Main", **by)
        subject = Subjects.objects.create(branches=branch, subject_name="Greek", subject_code="G1", no_of_exams=1, class_hours=1, **by)
        exam = Exams.objects.create(code="E1", subject=subject, exam_name="Greek 1", exam_type="descriptive", **by)
        self.sheet = StudentsExams.objects.create(student=self.student, exam=exam, subject=subject, timezone="UTC",
                                                  show_on_score=0, **by)
        self.answers = [
            DescriptiveAnswers.objects.create(
                assignment=self.sheet, answer="x", mark=0,
                question=DescriptiveQuestions.objects.create(exam=exam, question=f"Q{i}", mark=10, **by))
            for i in range(3)
        ]
        assignment = Assignments.objects.create(subject=subject, assignment_name="Essay", total_score=20, **by)
        self.work = StudentsAssignment.objects.create(student=self.student, assignment=assignment,
                                                      submitted_on=timezone.now(), **by)
        self.work_answers = [
            AssignmentAnswers.objects.create(
                assignment=assignment, student=self.student, answer_text="x",
                question=AssignmentQuestions.objects.create(assignment=assignment, question=f"Q{i}", mark=10, **by))
            for i in range(2)
        ]
        self.client.force_login(self.admin)

    def save(self, name, sheet, kind, marks):
        body = {"marks": [{"id": a.id, "type": kind, "marks": m} for a, m in marks]}
        return self.client.post(reverse(name, args=[sheet.id]), json.dumps(body), content_type="application/json")

    def save_exam(self, *marks):
        return self.save("update_answer_marks", self.sheet, "descriptive", marks)

    def save_work(self, *marks):
        return self.save("update_assignment_marks", self.work, "assignment", marks)

    def test_exam_single_and_all(self):
        a, b, c = self.answers
        self.assertEqual(self.save_exam((a, "7")).json()["total"], 7)
        self.assertEqual(self.save_exam((a, "8"), (b, "9"), (c, "10")).json()["total"], 27)
        self.sheet.refresh_from_db()
        self.assertEqual(self.sheet.show_on_score, 27)

    def test_one_bad_mark_saves_nothing(self):
        a, b, _ = self.answers
        for bad in ("11", "-1", "nan", "", "7.5"):
            resp = self.save_exam((a, "5"), (b, bad))
            self.assertEqual(resp.status_code, 400, bad)
            self.assertEqual(list(resp.json()["errors"]), [f"descriptive:{b.id}"])
            a.refresh_from_db()
            self.assertEqual(a.mark, 0)

    def test_unchanged_mark_above_maximum_does_not_block(self):
        a, b, _ = self.answers
        DescriptiveAnswers.objects.filter(id=a.id).update(mark=12)
        self.assertEqual(self.save_exam((a, "12"), (b, "5")).json()["total"], 17)

    def test_answers_of_other_sheets_are_rejected(self):
        other = StudentsExams.objects.create(student=self.student, exam=self.sheet.exam, timezone="UTC", show_on_score=0,
                                             created_by=self.admin, updated_by=self.admin)
        resp = self.save("update_answer_marks", other, "descriptive", [(self.answers[0], "5")])
        self.assertEqual(resp.status_code, 400)

    def test_assignment_single_and_all(self):
        a, b = self.work_answers
        self.assertEqual(self.save_work((a, "7.5")).json()["total"], 7.5)
        self.assertEqual(self.save_work((a, "8"), (b, "9.5")).json()["total"], 17.5)
        self.work.refresh_from_db()
        self.assertEqual(self.work.total_marks, 17.5)
        self.assertEqual(self.save_work((a, "11")).status_code, 400)

    def test_pages_show_update_all(self):
        for name, sheet in (("view_answer_sheet", self.sheet), ("view_assignment_answer_sheet", self.work)):
            self.assertContains(self.client.get(reverse(name, args=[sheet.id])), "Update All Marks")
