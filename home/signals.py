from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.db.models import Sum
from .models import ObjectiveAnswers, DescriptiveAnswers, StudentsExams

@receiver([post_save, post_delete], sender=ObjectiveAnswers)
@receiver([post_save, post_delete], sender=DescriptiveAnswers)
def update_exam_score(sender, instance, **kwargs):
    """
    Signal to update the total exam score (show_on_score) 
    whenever an objective or descriptive answer is saved or deleted.
    """
    # Skip during fixture loading (loaddata) to prevent DoNotExist and DB errors
    if kwargs.get('raw'):
        return

    student_exam = instance.assignment
    
    # Calculate sum of marks
    total_obj_marks = ObjectiveAnswers.objects.filter(assignment=student_exam).aggregate(Sum('mark'))['mark__sum'] or 0
    total_desc_marks = DescriptiveAnswers.objects.filter(assignment=student_exam).aggregate(Sum('mark'))['mark__sum'] or 0
    
    # Update score
    student_exam.show_on_score = total_obj_marks + total_desc_marks
    student_exam.save()


from .models import Payments


@receiver(post_save, sender=Payments)
def apply_installment_plan_payment(sender, instance, **kwargs):
    """Apply a confirmed installment-plan payment, whichever flow confirmed it (PayPal, webhook, admin)."""
    if kwargs.get('raw') or not instance.is_paid or not instance.fee_account_id:
        return
    from .installments import PLAN_PAYMENT_CODE, apply_confirmed_payment
    if instance.code != PLAN_PAYMENT_CODE:
        return
    import logging
    try:
        apply_confirmed_payment(instance)
    except Exception:
        # Never break the payment flow itself; the payment stays recorded and can be re-applied.
        logging.getLogger(__name__).exception("Failed to apply installment payment %s", instance.id)
