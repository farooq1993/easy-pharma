import json
import logging
from decimal import Decimal, InvalidOperation
from django.utils.decorators import method_decorator
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, ListView, UpdateView

from easypharma.models.doctor import DoctorModel

logger = logging.getLogger('easypharma.doctor')


class DoctorListView(LoginRequiredMixin, ListView):
    model = DoctorModel
    template_name = 'doctor/doctor_list.html'
    context_object_name = 'doctors'
    login_url = 'login/'

    def get_queryset(self):
        logger.debug('DoctorListView.get_queryset tenant=%s user=%s', self.request.tenant, self.request.user)
        return DoctorModel.objects.filter(tenant=self.request.tenant).order_by('-created_at')


class DoctorCreateView(LoginRequiredMixin, CreateView):
    model = DoctorModel
    template_name = 'doctor/doctor_form.html'
    fields = ['name', 'phone', 'email', 'qualification', 'specialization', 'doctor_commission', 'is_default']
    success_url = reverse_lazy('doctor_list')
    login_url = 'login/'

    def form_valid(self, form):
        form.instance.tenant = self.request.tenant
        logger.info('Creating doctor name=%s tenant=%s user=%s', form.instance.name, self.request.tenant, self.request.user)
        messages.success(self.request, 'Doctor added successfully.')
        return super().form_valid(form)


class DoctorUpdateView(LoginRequiredMixin, UpdateView):
    model = DoctorModel
    template_name = 'doctor/doctor_form.html'
    fields = ['name', 'phone', 'email', 'qualification', 'specialization', 'doctor_commission', 'is_default']
    success_url = reverse_lazy('doctor_list')
    login_url = 'login/'

    def get_queryset(self):
        return DoctorModel.objects.filter(tenant=self.request.tenant)

    def form_valid(self, form):
        logger.info('Updating doctor id=%s name=%s tenant=%s user=%s', form.instance.pk, form.instance.name, self.request.tenant, self.request.user)
        messages.success(self.request, 'Doctor updated successfully.')
        return super().form_valid(form)


class DoctorDeleteView(LoginRequiredMixin, DeleteView):
    model = DoctorModel
    success_url = reverse_lazy('doctor_list')
    login_url = 'login/'

    def get_queryset(self):
        return DoctorModel.objects.filter(tenant=self.request.tenant)

    def delete(self, request, *args, **kwargs):
        messages.success(self.request, 'Doctor deleted successfully.')
        return super().delete(request, *args, **kwargs)


# API View for AJAX operations
@method_decorator(login_required(login_url='login/'), name='dispatch')
class DoctorAPIView(ListView):
    @staticmethod
    def parse_commission(value):
        if value in (None, ''):
            return Decimal('0.00')
        commission = Decimal(str(value))
        if commission < 0 or commission > 100:
            raise ValueError('Commission must be between 0 and 100 percent.')
        return commission

    def get(self, request, *args, **kwargs):
        logger.debug('DoctorAPIView.get tenant=%s user=%s', request.tenant, request.user)
        doctors = DoctorModel.objects.filter(tenant=request.tenant).values(
            'id', 'name', 'phone', 'email', 'qualification', 'specialization', 'doctor_commission'
        )
        return JsonResponse(list(doctors), safe=False)

    def post(self, request, *args, **kwargs):
        try:
            data = json.loads(request.body)
            logger.info('DoctorAPIView.post tenant=%s user=%s data=%s', request.tenant, request.user, data)
            doctor = DoctorModel.objects.create(
                tenant=request.tenant,
                name=data['name'],
                phone=data.get('phone'),
                email=data.get('email'),
                qualification=data.get('qualification'),
                specialization=data.get('specialization'),
                doctor_commission=self.parse_commission(data.get('doctor_commission')),
                is_default=data.get('is_default', False)
            )
            logger.info('Doctor created id=%s name=%s', doctor.id, doctor.name)
            return JsonResponse({'success': True, 'id': doctor.id})
        except Exception as e:
            logger.exception('DoctorAPIView.post failed tenant=%s user=%s', request.tenant, request.user)
            return JsonResponse({'success': False, 'error': str(e)})

    def patch(self, request, *args, **kwargs):
        try:
            data = json.loads(request.body)
            logger.info('DoctorAPIView.patch tenant=%s user=%s data=%s', request.tenant, request.user, data)
            doctor = get_object_or_404(DoctorModel, id=data['id'], tenant=request.tenant)
            for field in ['name', 'phone', 'email', 'qualification', 'specialization', 'is_default']:
                if field in data:
                    setattr(doctor, field, data[field])
            if 'doctor_commission' in data:
                doctor.doctor_commission = self.parse_commission(data['doctor_commission'])
            doctor.save()
            logger.info('Doctor updated id=%s', doctor.id)
            return JsonResponse({'success': True})
        except Exception as e:
            logger.exception('DoctorAPIView.patch failed tenant=%s user=%s', request.tenant, request.user)
            return JsonResponse({'success': False, 'error': str(e)})

    def delete(self, request, *args, **kwargs):
        try:
            data = json.loads(request.body)
            logger.info('DoctorAPIView.delete tenant=%s user=%s data=%s', request.tenant, request.user, data)
            doctor = get_object_or_404(DoctorModel, id=data['id'], tenant=request.tenant)
            doctor.delete()
            logger.info('Doctor deleted id=%s', data.get('id'))
            return JsonResponse({'success': True})
        except Exception as e:
            logger.exception('DoctorAPIView.delete failed tenant=%s user=%s', request.tenant, request.user)
            return JsonResponse({'success': False, 'error': str(e)})


