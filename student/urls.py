from django.urls import path
from . import views
from . import fee_plan_views

urlpatterns = [
    # Student Dashboard
    path("index", views.student_index, name="student_index"), # Moved from home/urls.py: path("student_index",...
    path("", views.student_home, name="student_home"),
    path("references/", views.student_references, name="student_references"),
    path("handbook/view/", views.student_handbook_pdf, name="student_handbook_pdf"),
    path("subjects/", views.student_subjects, name="student_subjects"),
    path("subjects/<int:subject_id>/", views.student_subject_detail, name="student_subject_detail"),
    path("pending-assignment/", views.student_pending_assignment, name="student_pending_assignment"),
    path("submitted-assignment/", views.student_submitted_assignment, name="student_submitted_assignment"),
    path("exam-hall/", views.student_exam_hall, name="student_exam_hall"),
    path("score-card/", views.student_score_card, name="student_score_card"),
    path("class-recordings/", views.student_class_recordings, name="student_class_recordings"),
    path("profile/", views.student_profile_view, name="student_profile_view"),
    path("apply-church-admin/", views.apply_church_admin, name="apply_church_admin"),
    path('support/create/', views.student_support_create, name='student_support_create'),
    path("request-subject/", views.request_subject_view, name="request_subject"),
    path("exam-hall/request-exam/", views.student_request_exam, name="student_request_exam"),
    path("request-retest/<int:exam_id>/", views.student_request_retest, name="student_request_retest"),
    path("view-posts/", views.student_view_post, name="student_view_post"),
    path("change-password/", views.student_change_password, name="student_change_password"),
    path("view/<int:id>/", views.student_doubt_view, name="student_doubt_view"),
    
    # Payment
    path("make-payment/", views.make_payment, name="make_payment"),
    path("payment/save-temp/", views.save_payment_temp, name="save_payment_temp"),
    path("create-paypal-order/", views.create_paypal_order, name="create_paypal_order"),
    path("capture-paypal-order/", views.capture_paypal_order, name="capture_paypal_order"),
    path("process-direct-payment/", views.process_direct_payment, name="process_direct_payment"),
    path("capture-retest-payment/", views.capture_retest_payment, name="capture_retest_payment"),
    path("payment-success/", views.payment_success, name="payment_success"),
    path("payment-failed/", views.payment_failed, name="payment_failed"),
    path("doubts-answers/", views.student_doubts_answers, name="student_doubts_answers"),
    path('request-exam/submit/', views.submit_request_exam, name='submit-request-exam'),
    path("take-exam/<int:exam_id>/", views.take_exam, name="take_exam"),
    path("submit-exam/<int:exam_id>/", views.submit_exam, name="submit_exam"),
    path("autosave-exam/<int:exam_id>/", views.autosave_exam, name="autosave_exam"),
    path("ping-session/", views.ping_session, name="ping_session"),
    path("reschedule-exam/", views.student_reschedule_exam, name="student_reschedule_exam"),
    path("payment-input/", views.student_payment_input, name="student_payment_input"),
    path("my-payments/", views.student_my_payments, name="student_my_payments"),
    path("repay-invoice/<int:payment_id>/", views.student_repay_invoice, name="student_repay_invoice"),

    # Installment plans (0% interest)
    path("fee-plan/", fee_plan_views.student_fee_plan, name="student_fee_plan"),
    path("fee-plan/start/", fee_plan_views.student_fee_plan_start, name="student_fee_plan_start"),
    path("fee-plan/pay/", fee_plan_views.student_fee_plan_pay, name="student_fee_plan_pay"),
    path("fee-plan/create/", fee_plan_views.student_fee_plan_create, name="student_fee_plan_create"),
    path("fee-plan/undo/", fee_plan_views.student_fee_plan_undo, name="student_fee_plan_undo"),
    path("payment-pending/", fee_plan_views.student_payment_pending, name="student_payment_pending"),

    path("confirm-payment/", views.student_confirm_payment, name="student_confirm_payment"),
    path("confirm-payment/zelle/", views.confirm_payment_zelle, name="confirm_payment_zelle"),
    path("register/", views.signup_student, name="signup_student"),
    path('application/success/<str:student_id>/', views.student_application_success, name='student_application_success'),
    path("inactive/", views.student_inactive, name="student_inactive"),
    path("inactive/upload-certificates/", views.inactive_upload_certificates, name="inactive_upload_certificates"),
    path("inactive/plan/start/", fee_plan_views.inactive_plan_start, name="inactive_plan_start"),
    path("inactive/plan/pay/", fee_plan_views.inactive_plan_pay, name="inactive_plan_pay"),
    path("inactive/plan/undo/", fee_plan_views.inactive_plan_undo, name="inactive_plan_undo"),
    path("inactive/zelle/submit/", views.inactive_submit_zelle, name="inactive_submit_zelle"),
    path("inactive/paypal/create-order/", views.inactive_create_paypal_order, name="inactive_create_paypal_order"),
    path("inactive/paypal/capture-order/", views.inactive_capture_paypal_order, name="inactive_capture_paypal_order"),

    # API
    path("get-exams/<int:subject_id>/", views.get_exams, name="get_exams"),
    
    path('submit_assignment/<int:pk>', views.submit_assignment, name="submit_assignment" ),
    path("check-email/", views.check_email_availability, name="check_email_availability"),
]
