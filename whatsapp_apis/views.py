# Create your views here.
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from django.http import JsonResponse, HttpResponse
from whatsapp_apis.serializers import VerifyBusinessPhoneNumberSerializer, WhatsAppTemplateSerializer, WhatsAppTemplateEditSerializer
import sys
import requests
from utils.database import MongoDB
from utils.auth import token_required, decode_token
from UnderdogCrew.settings import API_KEY, FACEBOOK_APP_ID, WABA_ID
from rest_framework import status
from drf_yasg.utils import swagger_auto_schema
from drf_yasg import openapi
from datetime import datetime, timezone, timedelta
from bson.objectid import ObjectId
import pytz
import csv
import io
import json
import re
import math
from django.http import StreamingHttpResponse, JsonResponse
from openai import OpenAI
from UnderdogCrew.settings import OPEN_AI_KEY

client = OpenAI(api_key=OPEN_AI_KEY)

DELIM = "\n===VARIANT===\n"

def sse_event(obj: dict) -> str:
    # SSE requires each message as: data: <json>\n\n
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"




def _normalized_phone_expr(number_expr):
    """Strip +, spaces, and dashes from a phone stored as a string or number."""
    return {
        "$replaceAll": {
            "input": {
                "$replaceAll": {
                    "input": {
                        "$replaceAll": {
                            "input": {"$toString": {"$ifNull": [number_expr, ""]}},
                            "find": "+",
                            "replacement": "",
                        }
                    },
                    "find": " ",
                    "replacement": "",
                }
            },
            "find": "-",
            "replacement": "",
        }
    }


def _last_10_digits_expr(number_expr):
    """Aggregation expression: last 10 digits of a phone stored as string or number."""
    return {
        "$cond": {
            "if": {"$gt": [{"$strLenCP": _normalized_phone_expr(number_expr)}, 10]},
            "then": {
                "$substrCP": [
                    _normalized_phone_expr(number_expr),
                    {"$subtract": [{"$strLenCP": _normalized_phone_expr(number_expr)}, 10]},
                    10,
                ]
            },
            "else": _normalized_phone_expr(number_expr),
        }
    }


def phone_number_candidates(number):
    """Values a customer.number may be stored as for the same phone."""
    raw = str(number).strip() if number is not None else ""
    digits = "".join(ch for ch in raw if ch.isdigit())
    last10 = digits[-10:] if len(digits) >= 10 else digits
    candidates = []

    def add(value):
        if value is None or value == "" or value in candidates:
            return
        candidates.append(value)

    add(raw)
    add(digits)
    add(last10)
    if last10:
        add(f"91{last10}")
        add(f"+91{last10}")
    if digits:
        add(f"+{digits}")
    for value in (digits, last10, f"91{last10}" if last10 else ""):
        if value.isdigit():
            add(int(value))
    return candidates


def find_customer_by_phone(db, user_id, number):
    candidates = phone_number_candidates(number)
    if not candidates:
        return None
    return db.find_document("customers", {
        "user_id": user_id,
        "number": {"$in": candidates},
    })


def customer_display_name(customer, fallback=""):
    if not customer:
        return fallback
    name = customer.get("name")
    if name is None:
        return fallback
    name = str(name).strip()
    if name in ("", "nan", "NaN"):
        return fallback
    return name


def format_date(date_str, date_format="%d/%m/%Y"):
    # Convert string to date object
    if isinstance(date_str, str):
        given_date = datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S").date()
    elif isinstance(date_str, datetime):
        given_date = date_str.date()
    
    today = datetime.today().date()
    # Calculate the difference in days
    delta_days = (today - given_date).days

    if delta_days == 0:
        return date_str.strftime("%H:%M")  # Weekday name (Monday, Tuesday, etc.)
    elif delta_days == 1:
        return "Yesterday"
    elif 2 <= delta_days <= 7:
        return given_date.strftime("%A")  # Weekday name (Monday, Tuesday, etc.)
    else:
        return given_date.strftime(date_format)  # Default format dd/mm/yyyy


# Function to check phone number and country code
def check_phone_number(data, phone_number, country_code):
    for record in data.get('data', []):
        display_phone_number = record.get('display_phone_number', '').replace(" ", "")
        phone_number = phone_number.replace(" ", "")
        expected_number = f"{country_code}{phone_number}"
        print(expected_number)
        if display_phone_number == expected_number:
            return True, record
    return False, {}



# APIView with serializer integration
class VerifyBusinessPhoneNumber(APIView):
    @swagger_auto_schema(
        operation_description="Verify a business phone number",
        request_body=VerifyBusinessPhoneNumberSerializer,
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'business_id': openapi.Schema(type=openapi.TYPE_STRING),
                    'is_verified': openapi.Schema(type=openapi.TYPE_BOOLEAN),
                    'phone_number': openapi.Schema(type=openapi.TYPE_STRING),
                    'country_code': openapi.Schema(type=openapi.TYPE_STRING),
                }
            )),
            400: 'Bad Request',
            500: 'Internal Server Error'
        }
    )
    def post(self, request):
        try:
            # Validate incoming data with the serializer
            serializer = VerifyBusinessPhoneNumberSerializer(data=request.data)
            if serializer.is_valid():
                # Access validated data
                validated_data = serializer.validated_data
                phone_number = validated_data['phone_number']
                country_code = validated_data['country_code']

                url = "https://graph.facebook.com/v21.0/236353759566806/phone_numbers?fields=id,is_official_business_account,display_phone_number,verified_name"

                payload = {}
                headers = {
                    'Authorization': f'Bearer {API_KEY}'
                }

                response = requests.request("GET", url, headers=headers, data=payload)
                data = response.json()
                # Check and print result
                is_present, entry = check_phone_number(data, phone_number, country_code)
                print("Is the phone number present?", is_present)
                if is_present is True:
                    business_id = entry['id']
                else:
                    business_id = ""
                # Process the request further with validated data
                response_data = {
                    "message": "Message sent successfully",
                    "business_id": business_id,
                    "is_verified": is_present,
                    "phone_number": phone_number,
                    "country_code": country_code
                }
                return JsonResponse(response_data, safe=False, status=200)
            else:
                # If validation fails, return error response
                return JsonResponse({"errors": serializer.errors}, safe=False, status=400)
        except Exception as ex:
            print("Error on line {}".format(sys.exc_info()[-1].tb_lineno), type(ex).__name__, ex)
            error = {
                "message": "Something went wrong"
            }
            return JsonResponse(error, safe=False, status=500)


class MessageTemplates(APIView):
    @swagger_auto_schema(
        operation_description="Retrieve message templates",
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(type=openapi.TYPE_ARRAY, items=openapi.Schema(type=openapi.TYPE_OBJECT)),
                }
            )),
            400: 'Template not found',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id, current_user_email):
        try:
            db = MongoDB()
            user_info = db.find_document(collection_name="users", query={"_id": ObjectId(current_user_id)})
            if user_info is not None:
                waba_id = user_info['waba_id']
                api_key = user_info['api_key']
            else:
                return JsonResponse({"message": "User not found"}, safe=False, status=422)
            
            url = f"https://graph.facebook.com/v21.0/{waba_id}/message_templates"

            headers = {
                'Authorization': f'Bearer {api_key}'
            }
            response = requests.request("GET", url, headers=headers, data={})
            if response.status_code == 200:
                data = response.json()
                response_data = {
                    "message": "Message sent successfully",
                    "data": [entry for entry in data["data"] if entry.get("name") != "hello_world"]
                }
                return JsonResponse(response_data, safe=False, status=200)
            else:
                # If validation fails, return error response
                return JsonResponse({"errors": "Template not found"}, safe=False, status=400)
        except Exception as ex:
            print("Error on line {}".format(sys.exc_info()[-1].tb_lineno), type(ex).__name__, ex)
            error = {
                "message": "Something went wrong"
            }
            return JsonResponse(error, safe=False, status=500)
        

class WhatsAppTemplateView(APIView):
    @swagger_auto_schema(
        operation_description="Create WhatsApp message template",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        request_body=WhatsAppTemplateSerializer,
        responses={
            201: openapi.Response('Created', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(
                        type=openapi.TYPE_OBJECT,
                        properties={
                            'template_id': openapi.Schema(type=openapi.TYPE_STRING),
                            'fb_template_id': openapi.Schema(type=openapi.TYPE_STRING),
                            'name': openapi.Schema(type=openapi.TYPE_STRING),
                            'status': openapi.Schema(type=openapi.TYPE_STRING)
                        }
                    )
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def post(self, request, current_user_id, current_user_email):
        try:
            db = MongoDB()
            
            # Validate data using serializer
            serializer = WhatsAppTemplateSerializer(data=request.data)
            if not serializer.is_valid():
                return JsonResponse({
                    'message': 'Validation error',
                    'errors': serializer.errors
                }, status=status.HTTP_400_BAD_REQUEST)

            validated_data = serializer.validated_data

            # Check if template name already exists for this user
            existing_template = db.find_document('whatsapp_templates', {
                'user_id': current_user_id,
                'name': validated_data['name']
            })

            if existing_template:
                return JsonResponse({
                    'message': 'Template name already exists'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Get user's WABA ID
            user = db.find_document('users', {'_id': ObjectId(current_user_id)})
            waba_id = user.get('waba_id')
            api_key = user.get('api_key')

            # Call Facebook Graph API
            url = f"https://graph.facebook.com/v21.0/{waba_id}/message_templates"
            headers = {
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}'
            }

            fb_response = requests.post(
                url,
                headers=headers,
                json=validated_data
            )

            if fb_response.status_code != 200:
                return JsonResponse({
                    'message': 'Facebook API error',
                    'error': fb_response.json()
                }, status=status.HTTP_400_BAD_REQUEST)

            fb_data = fb_response.json()

            # Create template document
            template_data = {
                'user_id': current_user_id,
                'waba_id': waba_id,
                'fb_template_id': fb_data.get('id'),
                'name': validated_data['name'],
                'language': validated_data['language'],
                'category': validated_data['category'],
                'components': validated_data['components'],
                'status': fb_data.get('status', 'PENDING'),
                'created_at': datetime.now(timezone.utc),
                'updated_at': datetime.now(timezone.utc)
            }

            template_id = db.create_document('whatsapp_templates', template_data)

            return JsonResponse({
                'status': 'success',
                'message': 'Template created successfully',
                'data': {
                    'template_id': str(template_id),
                    'fb_template_id': fb_data.get('id'),
                    'name': template_data['name'],
                    'status': template_data['status']
                }
            }, status=status.HTTP_201_CREATED)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @swagger_auto_schema(
        operation_description="Get all WhatsApp message templates",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(
                        type=openapi.TYPE_ARRAY,
                        items=openapi.Schema(type=openapi.TYPE_OBJECT)
                    ),
                }
            )),
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, current_user_id, current_user_email):
        try:
            db = MongoDB()
            
            # Get all templates for the user
            templates = db.find_documents('whatsapp_templates', {
                'user_id': current_user_id
            })

            templates_data = []
            for template in templates:
                templates_data.append({
                    'id': str(template['_id']),
                    'name': template['name'],
                    'language': template['language'],
                    'category': template['category'],
                    'components': template['components'],
                    'status': template['status'],
                    'created_at': template['created_at'].isoformat(),
                    'updated_at': template['updated_at'].isoformat()
                })

            return JsonResponse({
                'status': 'success',
                'message': 'Templates retrieved successfully',
                'data': templates_data
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



    @swagger_auto_schema(
        operation_description="Delete a WhatsApp message template by ID",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'template_name',
                openapi.IN_QUERY,
                description="Name of the template to delete",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            404: 'Not Found',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def delete(self, request, current_user_id, current_user_email):
        try:
            template_name = request.query_params.get('template_name')
            if not template_name:
                return JsonResponse({
                    'message': 'template_name is required'
                }, status=status.HTTP_400_BAD_REQUEST)

            db = MongoDB()
            
            # Get user's WABA ID
            user = db.find_document('users', {'_id': ObjectId(current_user_id)})
            waba_id = user.get('waba_id')
            api_key = user.get('api_key')

            url = f"https://graph.facebook.com/v21.0/{waba_id}/message_templates?name={template_name}"

            headers = {
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}'
            }

            payload = {}

            response = requests.request("DELETE", url, headers=headers, data=payload)
            print(response.text)

            if response.status_code == 200:
                return JsonResponse({
                    'status': 'success',
                    'message': 'Template deleted successfully'
                }, status=status.HTTP_200_OK)
            else:
                return JsonResponse({
                    'status': 'error',
                    'message': 'Template not found or not deleted'
                }, status=status.HTTP_404_NOT_FOUND)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @swagger_auto_schema(
        operation_description="Edit a WhatsApp message template",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'template_id',
                openapi.IN_QUERY,
                description="Facebook template ID to edit",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        request_body=WhatsAppTemplateEditSerializer,
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'success': openapi.Schema(type=openapi.TYPE_BOOLEAN),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            403: 'Forbidden - Template cannot be edited',
            404: 'Not Found',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def put(self, request, current_user_id, current_user_email):
        try:
            template_id = request.query_params.get('template_id')
            if not template_id:
                return JsonResponse({
                    'message': 'template_id is required'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Use the serializer for validation
            serializer = WhatsAppTemplateEditSerializer(data=request.data)
            if not serializer.is_valid():
                return JsonResponse({
                    'message': 'Validation error',
                    'errors': serializer.errors
                }, status=status.HTTP_400_BAD_REQUEST)

            validated_data = serializer.validated_data
            category = validated_data.get('category')
            components = validated_data.get('components')

            db = MongoDB()
            
            # Get user's API key
            user = db.find_document('users', {'_id': ObjectId(current_user_id)})
            if not user:
                return JsonResponse({
                    'message': 'User not found'
                }, status=status.HTTP_404_NOT_FOUND)
            
            api_key = user.get('api_key')
            
            # First, get the current template to check its status
            get_url = f"https://graph.facebook.com/v23.0/{template_id}"
            get_headers = {
                'Authorization': f'Bearer {api_key}'
            }
            
            get_response = requests.get(get_url, headers=get_headers)
            
            if get_response.status_code != 200:
                return JsonResponse({
                    'message': 'Template not found or access denied',
                    'error': get_response.json() if get_response.content else 'No response content'
                }, status=status.HTTP_404_NOT_FOUND)
            
            template_data = get_response.json()
            template_status = template_data.get('status')
            
            # Check if template can be edited
            editable_statuses = ['APPROVED', 'REJECTED', 'PAUSED']
            if template_status not in editable_statuses:
                return JsonResponse({
                    'message': f'Template with status "{template_status}" cannot be edited. Only templates with status APPROVED, REJECTED, or PAUSED can be edited.'
                }, status=status.HTTP_403_FORBIDDEN)
            
            # Check if trying to edit category of an approved template
            if template_status == 'APPROVED' and category and category != template_data.get('category'):
                return JsonResponse({
                    'message': 'Cannot edit category of an approved template'
                }, status=status.HTTP_403_FORBIDDEN)

            # Prepare the edit request body
            edit_data = {}
            if category:
                edit_data['category'] = category
            if components:
                edit_data['components'] = components

            # Call Facebook Graph API to edit template
            edit_url = f"https://graph.facebook.com/v23.0/{template_id}"
            edit_headers = {
                'Content-Type': 'application/json',
                'Authorization': f'Bearer {api_key}'
            }

            edit_response = requests.post(
                edit_url,
                headers=edit_headers,
                json=edit_data
            )

            if edit_response.status_code != 200:
                return JsonResponse({
                    'message': 'Failed to edit template',
                    'error': edit_response.json() if edit_response.content else 'No response content'
                }, status=status.HTTP_400_BAD_REQUEST)

            fb_response_data = edit_response.json()

            # Update local database record if exists
            local_template = db.find_document('whatsapp_templates', {
                'user_id': current_user_id,
                'fb_template_id': template_id
            })
            
            if local_template:
                update_data = {
                    'updated_at': datetime.now(timezone.utc)
                }
                if category:
                    update_data['category'] = category
                if components:
                    update_data['components'] = components
                
                db.update_document(
                    'whatsapp_templates',
                    {'_id': local_template['_id']},
                    update_data
                )

            return JsonResponse({
                'status': 'success',
                'message': 'Template edited successfully',
                'success': fb_response_data.get('success', True),
                'template_id': template_id
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class WhatsAppTemplateByIdView(APIView):
    @swagger_auto_schema(
        operation_description="Get a specific WhatsApp template by ID from Facebook Graph API",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'template_id',
                openapi.IN_QUERY,
                description="Facebook Graph API template ID",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(type=openapi.TYPE_OBJECT),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            404: 'Not Found',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id, current_user_email):
        try:
            template_id = request.query_params.get('template_id')
            if not template_id:
                return JsonResponse({
                    'message': 'Template ID is required'
                }, status=status.HTTP_400_BAD_REQUEST)

            db = MongoDB()
            
            # Get user's API credentials
            user = db.find_document('users', {'_id': ObjectId(current_user_id)})
            if not user:
                return JsonResponse({
                    'message': 'User not found'
                }, status=status.HTTP_404_NOT_FOUND)

            api_key = user.get('api_key')
            if not api_key:
                return JsonResponse({
                    'message': 'WhatsApp Business API key not found. Please complete your business setup.'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Make request to Facebook Graph API
            url = f"https://graph.facebook.com/v23.0/{template_id}"
            headers = {
                'Authorization': f'Bearer {api_key}',
                'Content-Type': 'application/json'
            }

            response = requests.get(url, headers=headers, timeout=30)
            
            if response.status_code == 200:
                template_data = response.json()
                
                return JsonResponse({
                    'status': 'success',
                    'message': 'Template retrieved successfully',
                    'data': template_data
                }, status=status.HTTP_200_OK)
            elif response.status_code == 404:
                return JsonResponse({
                    'message': 'Template not found'
                }, status=status.HTTP_404_NOT_FOUND)
            else:
                error_data = response.json() if response.content else {}
                error_message = error_data.get("error", {}).get("message", "Unknown error")
                
                return JsonResponse({
                    'message': f'Failed to retrieve template: {error_message}',
                    'facebook_error': error_data
                }, status=status.HTTP_400_BAD_REQUEST)

        except requests.exceptions.RequestException as e:
            return JsonResponse({
                'message': f'Network error while fetching template: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class CustomersView(APIView):
    @swagger_auto_schema(
        operation_description="Get all the customers list",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                "start_date",
                openapi.IN_QUERY,
                description="Start date for filtering data (optional, format: YYYY-MM-DD)",
                type=openapi.TYPE_STRING,
                required=False,
            ),
            openapi.Parameter(
                "end_date",
                openapi.IN_QUERY,
                description="End date for filtering data (optional, format: YYYY-MM-DD)",
                type=openapi.TYPE_STRING,
                required=False,
            ),
            openapi.Parameter(
                "skip",
                openapi.IN_QUERY,
                description="skip the data",
                type=openapi.TYPE_INTEGER,
                required=False,
            ),
            openapi.Parameter(
                "limit",
                openapi.IN_QUERY,
                description="limit the data",
                type=openapi.TYPE_INTEGER,
                required=False,
            ),
            openapi.Parameter(
                "name",
                openapi.IN_QUERY,
                description="name for filtering data",
                type=openapi.TYPE_STRING,
                required=False,
            )
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(
                        type=openapi.TYPE_ARRAY,
                        items=openapi.Schema(type=openapi.TYPE_OBJECT)
                    ),
                }
            )),
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id=None, current_user_email=None):  # Accept additional parameters
        try:
            customer_details = []
            db = MongoDB()
            token = request.headers.get('Authorization')  # Extract the token from the Authorization header
            if token is None or not token.startswith('Bearer '):
                return JsonResponse({"message": "Authorization token is missing or invalid"}, status=401)

            token = token.split(' ')[1]  # Get the actual token part
            user_info = decode_token(token)  # Decode the token to get user information
            
            # Check if user_info is a dictionary
            if isinstance(user_info, dict) and 'user_id' in user_info:
                user_id = user_info['user_id']  # Access user_id from the decoded token
                print(f"user id: {user_id}")
            else:
                return JsonResponse({"message": "Invalid token or user information could not be retrieved"}, status=401)
            # Parse optional query parameters
            start_date = request.query_params.get("start_date", None)
            end_date = request.query_params.get("end_date", None)
            skip = int(request.query_params.get("skip", 0))
            limit = int(request.query_params.get("limit", 20))
            name_search = request.query_params.get("name", None)  # New parameter for name search

            # Validate and process date formats
            if start_date:
                try:
                    start_date_gmt = datetime.strptime(start_date, "%Y-%m-%d")

                    # Localize to Asia/Kolkata timezone
                    kolkata_timezone = pytz.timezone("Asia/Kolkata")
                    start_date = kolkata_timezone.localize(start_date_gmt)
                except ValueError:
                    return JsonResponse(
                        {"message": "Invalid start_date format. Use YYYY-MM-DD."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            if end_date:
                try:
                    end_date_gmt = datetime.strptime(end_date, "%Y-%m-%d")
                    end_date_gmt = end_date_gmt.replace(hour=23, minute=59, second=59, microsecond=59)

                    # Localize to Asia/Kolkata timezone
                    kolkata_timezone = pytz.timezone("Asia/Kolkata")
                    end_date = kolkata_timezone.localize(end_date_gmt)
                except ValueError:
                    return JsonResponse(
                        {"message": "Invalid end_date format. Use YYYY-MM-DD."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            
            # Build query filter based on dates and name
            query_filter = {"user_id": user_id, "status": 1}
            if start_date:
                query_filter["created_at"] = {"$gte": start_date}
            if end_date:
                if "created_at" in query_filter:
                    query_filter["created_at"]["$lte"] = end_date
                else:
                    query_filter["created_at"] = {"$lte": end_date}
            if name_search:  # Add name search to the query filter
                query_filter["name"] = {"$regex": name_search, "$options": "i"}  # Case-insensitive search
            
            print(f"query filter: {query_filter}")
            # Fetch data from database
            sort_order = [("_id", -1)]  # Sorting in descending order
            skip_count = skip
            limit_count = limit

            customer_data = db.find_documents(collection_name="customers", query=query_filter, skip=skip_count, limit=limit_count, sort=sort_order)
            customer_count = db.find_documents_count(collection_name="customers", query=query_filter)
            for _customer in customer_data:
                customer_details.append(
                    {
                        "name": _customer['name'],
                        "number": _customer['number'],
                        "id": str(_customer['_id']),
                    }
                )

            if len(customer_details) > 0:
                return JsonResponse({
                    'status': 'success',
                    'message': 'Customer retrieved successfully',
                    'data': customer_details,
                    "count": customer_count
                }, status=status.HTTP_200_OK)
            else:
                return JsonResponse({
                    'status': 'success',
                    'message': 'Customer not Found',
                    'data': customer_details,
                    "count": customer_count
                }, status=status.HTTP_404_NOT_FOUND)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        


class CustomersChatLogs(APIView):

    @swagger_auto_schema(
        operation_description="Get chat history for a customer number, including the customer name.",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                "number",
                openapi.IN_QUERY,
                description="number of the user for whom need to fetch the history",
                type=openapi.TYPE_STRING,
                required=True,
            )
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'data': openapi.Schema(
                        type=openapi.TYPE_ARRAY,
                        items=openapi.Schema(type=openapi.TYPE_OBJECT)
                    ),
                }
            )),
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id=None, current_user_email=None):  # Accept additional parameters
        try:
            customer_chat_details = []
            db = MongoDB()
            token = request.headers.get('Authorization')  # Extract the token from the Authorization header
            if token is None or not token.startswith('Bearer '):
                return JsonResponse({"message": "Authorization token is missing or invalid"}, status=401)

            token = token.split(' ')[1]  # Get the actual token part
            user_info = decode_token(token)  # Decode the token to get user information
            
            # Check if user_info is a dictionary
            if isinstance(user_info, dict) and 'user_id' in user_info:
                user_id = user_info['user_id']  # Access user_id from the decoded token
                print(f"user id: {user_id}")
            else:
                return JsonResponse({"message": "Invalid token or user information could not be retrieved"}, status=401)
            
            # Build query filter based on dates and name
            number = request.query_params.get("number", None)
            if number is None:
                return JsonResponse({"message": "Number is invalid"}, status=422)
            
            query_filter = {"user_id": user_id, "number": f"91{number}"}
            print(f"query filter: {query_filter}")
            sort_order = [("_id", 1)]  # Sorting in descending order

            customer_details = find_customer_by_phone(db, user_id, number)
            customer_name = customer_display_name(customer_details, fallback=f"{number}")

            # if customer_details is None:
            #     return JsonResponse({"message": "Number is invalid"}, status=422)

            # Mark unread/incoming messages as read when user opens this chat
            db.update_documents(
                collection_name="whatsapp_message_logs",
                query={
                    **query_filter,
                    "message_status": "received",
                    "msg_type": {"$ne": 1},
                },
                update_data={"msg_type": 1},
                set_updated_at=False,
            )

            customer_chat_data = db.find_documents(collection_name="whatsapp_message_logs", query=query_filter, sort=sort_order)
            for _customer in customer_chat_data:
                if _customer['message_status'] in ['read', 'delivered', 'sent', 'error', 'failed']:
                    msg_type = 1
                else:
                    msg_type = 2

                def convert_to_ist(timestamp):
                    if timestamp is None:
                        return None
                    # If timestamp is an integer (Unix timestamp)
                    if isinstance(timestamp, (int, float)):
                        timestamp = datetime.fromtimestamp(timestamp, pytz.UTC)
                    # If timestamp doesn't have timezone info, assume UTC
                    elif isinstance(timestamp, datetime) and timestamp.tzinfo is None:
                        timestamp = pytz.UTC.localize(timestamp)
                    # Convert to IST
                    return timestamp.astimezone(pytz.timezone('Asia/Kolkata'))

                customer_chat_details.append(
                    {
                        "number": _customer['number'],
                        "customer_name": customer_name,
                        "message": _customer['message'],
                        "attachment": _customer['attachment'] if "attachment" in _customer else False,
                        "attachment_url": _customer['attachment_url'] if "attachment_url" in _customer else None,
                        "created_at": _customer.get('created_at'),
                        "updated_at": _customer.get('updated_at'),
                        "sent_at": convert_to_ist(_customer.get('sent_at')),
                        "read_at": convert_to_ist(_customer.get('read_at')),
                        "status": _customer['message_status'],
                        "msg_type": msg_type
                    }
                )

            customers = {
                "name": customer_name,
                "customer_name": customer_name,
                "number": str(customer_details['number']) if customer_details is not None else f"{number}"
            }

            if len(customer_chat_details) > 0:
                return JsonResponse({
                    'status': 'success',
                    'message': 'Customer retrieved successfully',
                    'data': customer_chat_details,
                    "customer": customers,
                    "customer_name": customer_name,
                }, status=status.HTTP_200_OK)
            else:
                return JsonResponse({
                    'status': 'success',
                    'message': 'Customer not Found',
                    'data': customer_chat_details,
                    'customer': customers,
                    'customer_name': customer_name,
                }, status=status.HTTP_404_NOT_FOUND)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



class UniqueChatList(APIView):
    DEFAULT_LIMIT = 20
    MAX_LIMIT = 100

    @staticmethod
    def _read_non_negative_int(params, key):
        raw = params.get(key)
        if raw in (None, ""):
            return None
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"'{key}' must be an integer")
        if value < 0:
            raise ValueError(f"'{key}' must be zero or a positive integer")
        return value

    @swagger_auto_schema(
        operation_description=(
            "Get the latest message for each unique user number, including customer names. "
            "Each chat includes is_within_24_hours: true when the latest message is within the last 24 hours, otherwise false. "
            "Pagination is opt-in: pass page and/or limit (or skip) to receive one page plus a pagination object; "
            "without them the full list is returned, as before."
        ),
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'search',
                openapi.IN_QUERY,
                description="Searched text based on name",
                type=openapi.TYPE_STRING,
                required=False
            ),
            openapi.Parameter(
                'number',
                openapi.IN_QUERY,
                description="Return only the conversation for this phone number (10-digit or with 91 prefix)",
                type=openapi.TYPE_STRING,
                required=False
            ),
            openapi.Parameter(
                'page',
                openapi.IN_QUERY,
                description="Page number, starting at 1 (enables pagination)",
                type=openapi.TYPE_INTEGER,
                required=False
            ),
            openapi.Parameter(
                'limit',
                openapi.IN_QUERY,
                description="Conversations per page, default 20, max 100 (enables pagination)",
                type=openapi.TYPE_INTEGER,
                required=False
            ),
            openapi.Parameter(
                'skip',
                openapi.IN_QUERY,
                description="Number of conversations to skip; overrides page when given (enables pagination)",
                type=openapi.TYPE_INTEGER,
                required=False
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'chat_list': openapi.Schema(
                        type=openapi.TYPE_ARRAY,
                        items=openapi.Schema(type=openapi.TYPE_OBJECT)
                    ),
                    'pagination': openapi.Schema(
                        type=openapi.TYPE_OBJECT,
                        description="Present only when pagination is requested",
                        properties={
                            'page': openapi.Schema(type=openapi.TYPE_INTEGER),
                            'limit': openapi.Schema(type=openapi.TYPE_INTEGER),
                            'skip': openapi.Schema(type=openapi.TYPE_INTEGER),
                            'total': openapi.Schema(type=openapi.TYPE_INTEGER),
                            'total_pages': openapi.Schema(type=openapi.TYPE_INTEGER),
                            'has_next': openapi.Schema(type=openapi.TYPE_BOOLEAN),
                            'has_previous': openapi.Schema(type=openapi.TYPE_BOOLEAN),
                        }
                    ),
                }
            )),
            400: 'Invalid pagination parameters',
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id=None, current_user_email=None):
        try:
            db = MongoDB()
            token = request.headers.get('Authorization')

            if not token or not token.startswith('Bearer '):
                return JsonResponse({"message": "Authorization token is missing or invalid"}, status=401)

            token = token.split(' ')[1]
            user_info = decode_token(token)

            if not isinstance(user_info, dict) or 'user_id' not in user_info:
                return JsonResponse({"message": "Invalid token or user information could not be retrieved"}, status=401)

            user_id = user_info['user_id']

            # Pagination (opt-in so existing API consumers keep getting the full list)
            params = request.query_params
            try:
                page_param = self._read_non_negative_int(params, 'page')
                limit_param = self._read_non_negative_int(params, 'limit')
                skip_param = self._read_non_negative_int(params, 'skip')
            except ValueError as e:
                return JsonResponse({'status': 'error', 'message': str(e)}, status=status.HTTP_400_BAD_REQUEST)

            paginate = any(v is not None for v in (page_param, limit_param, skip_param))
            limit = min(limit_param or self.DEFAULT_LIMIT, self.MAX_LIMIT)
            if skip_param is not None:
                skip = skip_param
                page = skip // limit + 1
            else:
                page = max(page_param or 1, 1)
                skip = (page - 1) * limit

            # Get current time in Asia/Kolkata timezone
            kolkata_tz = pytz.timezone('Asia/Kolkata')
            current_time = datetime.now(kolkata_tz)
            twenty_four_hours_ago = current_time - timedelta(hours=24)

            match_query = {
                "user_id": user_id,
                "$expr": {
                    "$eq": [{"$strLenCP": "$number"}, 12]
                }
            }

            number_filter = "".join(ch for ch in params.get('number', '') if ch.isdigit())[-10:]
            if number_filter:
                match_query["number"] = f"91{number_filter}"

            search_text = params.get('search', '').strip()

            customer_match = {
                "$expr": {
                    "$and": [
                        {"$eq": ["$user_id", user_id]},
                        {"$eq": [_last_10_digits_expr("$number"), "$$phone_digits"]},
                        {"$ne": ["$$phone_digits", ""]},
                    ]
                }
            }
            if search_text:
                customer_match["name"] = {"$regex": re.escape(search_text), "$options": "i"}

            # Filter and group message logs first, then join customers once per
            # conversation (instead of once per message log).
            pipeline = [
                {"$match": match_query},
                {"$sort": {"updated_at": -1}},
                {"$group": {
                    "_id": "$number",
                    "last_message": {"$first": "$message"},
                    "last_message_time": {"$first": "$updated_at"},
                    "message_status": {"$first": "$message_status"},
                    "template_name": {"$first": "$template_name"},
                    "sent_at": {"$first": "$sent_at"},
                    "delivered_at": {"$first": "$delivered_at"},
                    "failed_at": {"$first": "$failed_at"},
                    "stored_msg_type": {"$first": "$msg_type"},
                }},
                # Match customers whether number is stored as 10 digits, 91-prefix, +91, string, or int
                {"$lookup": {
                    "from": "customers",
                    "let": {
                        "phone_digits": _last_10_digits_expr("$_id")
                    },
                    "pipeline": [
                        {"$match": customer_match},
                        {"$project": {"name": 1}},
                        {"$limit": 1},
                    ],
                    "as": "customer_info"
                }},
            ]
            if search_text:
                # Only keep conversations that have matching customers when searching
                pipeline.append({"$match": {"customer_info": {"$ne": []}}})

            # _id as tie-breaker keeps page boundaries stable
            pipeline.append({"$sort": {"last_message_time": -1, "_id": 1}})

            page_stages = [
                {"$unwind": {
                    "path": "$customer_info",
                    "preserveNullAndEmptyArrays": True
                }},
                {"$project": {
                    "customer_name": {"$ifNull": ["$customer_info.name", ""]},
                    "last_message": 1,
                    "last_message_time": 1,
                    "message_status": 1,
                    "template_name": 1,
                    "sent_at": 1,
                    "delivered_at": 1,
                    "failed_at": 1,
                    "attachment_url": 1,
                    "msg_type": {
                        "$cond": {
                            "if": {
                                "$or": [
                                    {"$in": ["$message_status", ["read", "delivered", "sent", "error"]]},
                                    {"$eq": ["$stored_msg_type", 1]},
                                ]
                            },
                            "then": 1,
                            "else": 2
                        }
                    },
                    "is_within_24_hours": {
                        "$gte": ["$last_message_time", twenty_four_hours_ago]
                    }
                }},
            ]

            if paginate:
                pipeline.append({"$facet": {
                    "data": [{"$skip": skip}, {"$limit": limit}, *page_stages],
                    "total": [{"$count": "count"}],
                }})
                facet_result = db.aggregate(collection_name="whatsapp_message_logs", pipeline=pipeline)
                facet = facet_result[0] if facet_result else {}
                chat_list_data = facet.get("data", [])
                total_rows = facet.get("total") or []
                total = total_rows[0]["count"] if total_rows else 0
            else:
                pipeline.extend(page_stages)
                chat_list_data = db.aggregate(collection_name="whatsapp_message_logs", pipeline=pipeline)
                total = len(chat_list_data)

            chat_list = []
            for chat in chat_list_data:
                msg_type = chat.get("msg_type", 2)
                number = chat.get("_id")[2:] if chat.get("_id") else ""
                customer_name = chat.get("customer_name") or ""
                if not isinstance(customer_name, str):
                    customer_name = str(customer_name)
                customer_name = customer_name.strip()
                if customer_name in ("nan", "NaN"):
                    customer_name = ""
                # Fall back to the phone number so every grouped conversation is
                # returned (keeps page sizes and totals consistent).
                profile_name = customer_name or chat.get("_id") or "Unknown"

                last_message_time = chat.get("last_message_time")
                changed_date = format_date(date_str=last_message_time)

                chat_list.append({
                    "number": number,
                    "customer_name": profile_name,
                    "profile_name": profile_name,
                    "last_message": chat.get("last_message", ""),
                    "last_message_time": last_message_time,
                    "date": changed_date,
                    "status": chat.get("message_status", ""),
                    "template_name": chat.get("template_name", ""),
                    "sent_at": chat.get("sent_at"),
                    "delivered_at": chat.get("delivered_at"),
                    "unread_count": 0 if msg_type == 1 else 1,
                    "failed_at": chat.get("failed_at"),
                    "msg_type": chat.get("msg_type", 2),  # Default to 2 if not found
                    "is_within_24_hours": bool(chat.get("is_within_24_hours", False)),
                    "attachment_url": chat.get("attachment_url", "")
                })

            pagination = None
            if paginate:
                pagination = {
                    "page": page,
                    "limit": limit,
                    "skip": skip,
                    "total": total,
                    "total_pages": math.ceil(total / limit) if total else 0,
                    "has_next": skip + limit < total,
                    "has_previous": skip > 0,
                }

            if total > 0:
                response = {
                    'status': 'success',
                    'message': 'Unique chat list retrieved successfully',
                    'chat_list': chat_list
                }
                if pagination:
                    response['pagination'] = pagination
                return JsonResponse(response, status=status.HTTP_200_OK)
            else:
                response = {
                    'status': 'error',
                    'message': 'Unique chat list not found',
                    'chat_list': []
                }
                if pagination:
                    response['pagination'] = pagination
                return JsonResponse(response, status=status.HTTP_404_NOT_FOUND)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FacebookFileUploadView(APIView):
    parser_classes = (MultiPartParser, FormParser)
    
    @swagger_auto_schema(
        operation_description="Upload a file to Facebook for WhatsApp templates",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'file',
                openapi.IN_FORM,
                description="File to upload",
                type=openapi.TYPE_FILE,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'file_handle': openapi.Schema(type=openapi.TYPE_STRING),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def post(self, request, current_user_id, current_user_email):
        try:
            if 'file' not in request.FILES:
                return JsonResponse({
                    'message': 'No file provided'
                }, status=status.HTTP_400_BAD_REQUEST)

            file = request.FILES['file']
            
            # Validate file type
            allowed_types = ['application/pdf', 'image/jpeg', 'image/jpg', 'image/png', 'video/mp4']
            if file.content_type not in allowed_types:
                return JsonResponse({
                    'message': f'Invalid file type. Allowed types: {", ".join(allowed_types)}'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Step 1: Start upload session
            session_response = requests.post(
                f"https://graph.facebook.com/v22.0/{FACEBOOK_APP_ID}/uploads",
                params={
                    'access_token': API_KEY,
                    'file_length': file.size,
                    'file_type': file.content_type,
                    'file_name': file.name
                }
            )

            if session_response.status_code != 200:
                return JsonResponse({
                    'message': 'Failed to initiate upload session',
                    'error': session_response.json()
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            upload_session_id = session_response.json()['id'].split(':')[1]

            # Step 2: Upload the file
            headers = {
                'Authorization': f'OAuth {API_KEY}',
                'file_offset': '0'
            }

            upload_response = requests.post(
                f"https://graph.facebook.com/v22.0/upload:{upload_session_id}",
                headers=headers,
                data=file.read()
            )

            print(f"upload_response: {upload_response}")

            if upload_response.status_code != 200:
                return JsonResponse({
                    'message': 'Failed to upload file',
                    'error': upload_response.json()
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            file_handle = upload_response.json().get('h')

            return JsonResponse({
                'status': 'success',
                'file_handle': file_handle,
                'upload_session_id': upload_session_id
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @swagger_auto_schema(
        operation_description="Resume an interrupted file upload",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'upload_session_id',
                openapi.IN_QUERY,
                description="Upload session ID",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'file',
                openapi.IN_FORM,
                description="File to upload",
                type=openapi.TYPE_FILE,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'file_handle': openapi.Schema(type=openapi.TYPE_STRING),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def put(self, request, current_user_id, current_user_email):
        try:
            upload_session_id = request.GET.get('upload_session_id')
            if not upload_session_id:
                return JsonResponse({
                    'message': 'Upload session ID is required'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Get current offset
            offset_response = requests.get(
                f"https://graph.facebook.com/v22.0/upload:{upload_session_id}",
                headers={'Authorization': f' {API_KEY}'}
            )

            if offset_response.status_code != 200:
                return JsonResponse({
                    'message': 'Failed to get upload offset',
                    'error': offset_response.json()
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            file_offset = offset_response.json().get('file_offset', 0)

            # Resume upload
            file = request.FILES.get('file')
            if not file:
                return JsonResponse({
                    'message': 'No file provided'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Seek to the offset position
            file.seek(file_offset)

            headers = {
                'Authorization': f'OAuth {API_KEY}',
                'file_offset': str(file_offset)
            }

            upload_response = requests.post(
                f"https://graph.facebook.com/v22.0/upload:{upload_session_id}",
                headers=headers,
                data=file.read()
            )

            if upload_response.status_code != 200:
                return JsonResponse({
                    'message': 'Failed to resume upload',
                    'error': upload_response.json()
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            file_handle = upload_response.json().get('h')

            # Update upload record in database
            db = MongoDB()
            db.update_document(
                'facebook_uploads',
                {'upload_session_id': upload_session_id},
                {
                    'file_handle': file_handle,
                    'updated_at': datetime.now(timezone.utc),
                    'status': 'completed'
                }
            )

            return JsonResponse({
                'status': 'success',
                'file_handle': file_handle
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ContactImportView(APIView):
    parser_classes = (MultiPartParser, FormParser)
    
    @swagger_auto_schema(
        operation_description="Import contacts from CSV file",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
            openapi.Parameter(
                'file',
                openapi.IN_FORM,
                description="CSV file containing contacts (columns: name, number)",
                type=openapi.TYPE_FILE,
                required=True
            ),
        ],
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                    'imported_count': openapi.Schema(type=openapi.TYPE_INTEGER),
                    'failed_count': openapi.Schema(type=openapi.TYPE_INTEGER),
                    'errors': openapi.Schema(type=openapi.TYPE_ARRAY, items=openapi.Schema(type=openapi.TYPE_STRING)),
                }
            )),
            400: 'Bad Request',
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def post(self, request, current_user_id=None, current_user_email=None):
        try:
            if 'file' not in request.FILES:
                return JsonResponse({
                    'message': 'No file provided'
                }, status=status.HTTP_400_BAD_REQUEST)

            csv_file = request.FILES['file']
            if not csv_file.name.endswith('.csv'):
                return JsonResponse({
                    'message': 'File must be a CSV'
                }, status=status.HTTP_400_BAD_REQUEST)

            # Read CSV file
            try:
                decoded_file = csv_file.read().decode('utf-8')
            except UnicodeDecodeError:
                try:
                    csv_file.seek(0)
                    decoded_file = csv_file.read().decode('utf-8-sig')
                except UnicodeDecodeError:
                    return JsonResponse({
                        'message': 'Unable to decode CSV file. Please ensure it is UTF-8 encoded.'
                    }, status=status.HTTP_400_BAD_REQUEST)
            
            csv_reader = csv.DictReader(io.StringIO(decoded_file))
            
            # Validate CSV headers
            required_headers = ['name', 'number']
            if not all(header.lower() in [h.lower() for h in csv_reader.fieldnames] for header in required_headers):
                return JsonResponse({
                    'message': f'CSV must contain columns: {", ".join(required_headers)}. Found: {", ".join(csv_reader.fieldnames or [])}'
                }, status=status.HTTP_400_BAD_REQUEST)
            
            db = MongoDB()
            imported_count = 0
            failed_count = 0
            errors = []

            for row_num, row in enumerate(csv_reader, start=2):  # Start from 2 because row 1 is header
                try:
                    # Get values with case-insensitive matching
                    name = None
                    number = None
                    for key, value in row.items():
                        if key.lower() == 'name':
                            name = str(value).strip() if value else None
                        elif key.lower() == 'number':
                            number = str(value).strip() if value else None
                    
                    # Validate required fields
                    if not name or not number:
                        failed_count += 1
                        errors.append(f"Row {row_num}: Missing name or number")
                        continue

                    # Clean phone number (remove spaces, hyphens, and ensure it starts with 91)
                    phone_number = ''.join(filter(str.isdigit, str(number)))
                    
                    # Validate phone number length
                    if len(phone_number) < 10:
                        failed_count += 1
                        errors.append(f"Row {row_num}: Invalid phone number '{number}' - too short")
                        continue
                    
                    # Add country code if not present
                    if not phone_number.startswith('+91'):
                        if len(phone_number) == 10:
                            phone_number = f"+91{phone_number}"
                        else:
                            failed_count += 1
                            errors.append(f"Row {row_num}: Invalid phone number '{number}' - incorrect format")
                            continue

                    # Check if contact already exists
                    existing_contact = db.find_document('customers', {
                        'user_id': current_user_id,
                        'number': phone_number
                    })

                    if existing_contact:
                        # Update existing contact
                        db.update_document(
                            'customers',
                            {'_id': existing_contact['_id']},
                            {
                                'name': name,
                                'updated_at': datetime.now(timezone.utc)
                            }
                        )
                    else:
                        # Create new contact
                        contact_data = {
                            'user_id': current_user_id,
                            'name': name,
                            'number': phone_number,
                            'source': 'import',
                            'tags': "imported",
                            'status': 1,
                            'created_at': datetime.now(timezone.utc),
                            'updated_at': datetime.now(timezone.utc)
                        }
                        db.create_document('customers', contact_data)

                    imported_count += 1
                except Exception as e:
                    failed_count += 1
                    errors.append(f"Row {row_num}: {str(e)}")

            return JsonResponse({
                'status': 'success',
                'message': f'Import completed. {imported_count} contacts imported, {failed_count} failed.',
                'imported_count': imported_count,
                'failed_count': failed_count,
                'errors': errors[:10]  # Limit errors to first 10
            }, status=status.HTTP_200_OK)

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class ContactExportView(APIView):
    
    @swagger_auto_schema(
        operation_description="Export contacts to CSV file",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        responses={
            200: 'CSV/JSON file download',
            401: 'Unauthorized',
            404: 'No contacts found',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def get(self, request, current_user_id=None, current_user_email=None):
        try:
            db = MongoDB()
            export_format = 'csv'
            
            print(f"current_user_id: {current_user_id}")
            # Get all contacts for the user
            contacts = db.find_documents('customers', {
                'user_id': current_user_id,
                'status': 1
            })

            if not contacts:
                return JsonResponse({
                    'message': 'No contacts found to export'
                }, status=status.HTTP_404_NOT_FOUND)

            if export_format == 'json':
                # Export as JSON
                contacts_data = []
                for contact in contacts:
                    phone_number = contact['number']
                    if phone_number.startswith('+91'):
                        phone_number = phone_number[3:]
                    contacts_data.append({
                        'name': contact['name'],
                        'number': phone_number,
                    })
                
                response = JsonResponse({
                    'status': 'success',
                    'total_contacts': len(contacts_data),
                    'contacts': contacts_data
                }, status=status.HTTP_200_OK)
                response['Content-Disposition'] = 'attachment; filename="contacts.json"'
                return response
            
            else:
                # Export as CSV (default)
                output = io.StringIO()
                writer = csv.writer(output)
                
                # Write header
                writer.writerow(['name', 'number'])
                
                # Write data
                for contact in contacts:
                    # Remove '91' prefix from phone number for export
                    phone_number = contact['number']
                    if phone_number.startswith('+91'):
                        phone_number = phone_number[3:]
                    
                    writer.writerow([
                        contact['name'], 
                        phone_number,
                    ])

                # Create the HttpResponse object with CSV data
                response = HttpResponse(
                    output.getvalue(),
                    content_type='text/csv'
                )
                response['Content-Disposition'] = 'attachment; filename="contacts.csv"'
                
                return response

        except Exception as e:
            return JsonResponse({
                'message': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


AI_TEMPLATE_BUTTON_TYPES = ("QUICK_REPLY", "MARKETING_OPT_OUT", "URL", "PHONE_NUMBER", "COPY_CODE")
# Max buttons per type, matching WhatsApp limits shown in the template builder UI
AI_TEMPLATE_BUTTON_LIMITS = {
    "QUICK_REPLY": 10,
    "MARKETING_OPT_OUT": 1,
    "URL": 2,
    "PHONE_NUMBER": 1,
    "COPY_CODE": 1,
}
AI_TEMPLATE_MAX_BUTTONS = 10


def _normalize_ai_template_buttons(buttons, template_category):
    """Clean AI generated buttons: valid types, per-type limits and field lengths."""
    counts = {}
    cleaned = []
    for btn in buttons or []:
        if isinstance(btn, str):
            btn = {"type": "QUICK_REPLY", "text": btn}
        if not isinstance(btn, dict):
            continue
        btn_type = str(btn.get("type", "")).upper()
        if btn_type not in AI_TEMPLATE_BUTTON_TYPES:
            continue
        if btn_type == "MARKETING_OPT_OUT" and template_category != "MARKETING":
            continue
        if counts.get(btn_type, 0) >= AI_TEMPLATE_BUTTON_LIMITS[btn_type]:
            continue
        if len(cleaned) >= AI_TEMPLATE_MAX_BUTTONS:
            break

        text = str(btn.get("text") or "")
        text = re.sub(r"\{\{.*?\}\}", "", text)
        text = re.sub(r"[ ]{2,}", " ", text).strip()
        if btn_type == "MARKETING_OPT_OUT":
            text = "Stop promotions"
        elif btn_type == "COPY_CODE":
            text = "Copy offer code"
        if not text:
            continue

        cleaned.append({
            "type": btn_type,
            "text": text[:25],
            "url": str(btn.get("url") or "").strip() if btn_type == "URL" else "",
            "phone_number": str(btn.get("phone_number") or "").strip() if btn_type == "PHONE_NUMBER" else "",
            "offer_code": str(btn.get("offer_code") or "").strip()[:15] if btn_type == "COPY_CODE" else "",
        })
        counts[btn_type] = counts.get(btn_type, 0) + 1
    return cleaned


_TEMPLATE_VARIABLE_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}", re.DOTALL)


def _template_language_fillers(language):
    """Short words used only when a generated body breaks Meta variable rules."""
    lang = str(language or "english").strip().lower()
    if "hindi" in lang or lang in {"hi", "hi_in"}:
        return "नमस्ते, ", " धन्यवाद।", " और "
    if "gujarati" in lang or lang in {"gu", "gu_in"}:
        return "નમસ્તે, ", " આભાર.", " અને "
    if "marathi" in lang or lang in {"mr", "mr_in"}:
        return "नमस्कार, ", " धन्यवाद.", " आणि "
    return "Hello, ", " Thank you.", " and "


def _normalize_template_name(name, index, used_names):
    raw = str(name or "").strip().lower()
    raw = re.sub(r"[^a-z0-9_]+", "_", raw)
    raw = re.sub(r"_+", "_", raw).strip("_")
    raw = re.sub(r"^[0-9_]+", "", raw)
    if not raw:
        raw = f"template_variant_{index}"
    base = raw[:60]
    candidate = base
    suffix_n = 2
    while candidate in used_names:
        suffix = f"_{suffix_n}"
        candidate = f"{base[:60 - len(suffix)]}{suffix}"
        suffix_n += 1
    used_names.add(candidate)
    return candidate


def _body_edge_is_variable(text, edge):
    if edge == "start":
        value = text.lstrip(" \n")
        value = re.sub(r"^[*_~`]+", "", value)
        return bool(re.match(r"\{\{\d+\}\}", value))
    value = text.rstrip()
    value = re.sub(r"[*_~`]+$", "", value).rstrip()
    value = re.sub(r"[.!?।]+$", "", value).rstrip()
    return bool(re.search(r"\{\{\d+\}\}$", value))


def _normalize_template_message(message, language):
    """Apply Meta body rules: sequential variables, spacing, and clear context."""
    text = str(message or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    prefix, suffix, connector = _template_language_fillers(language)
    kept_keys = []

    def _replace_variable(match):
        inner = match.group(1).replace("\n", "").replace("\r", "")
        if re.search(r"[#$%]", inner):
            inner = re.sub(r"[#$%]", "", inner)
        number = re.search(r"\d+", inner)
        if not number or not re.fullmatch(r"\d+", inner.strip()):
            if not number:
                return ""
        key = number.group(0)
        if key not in kept_keys:
            if len(kept_keys) >= 5:
                return ""
            kept_keys.append(key)
        return "{{" + str(kept_keys.index(key) + 1) + "}}"

    text = _TEMPLATE_VARIABLE_RE.sub(_replace_variable, text)

    for _ in range(5):
        updated = re.sub(
            r"(\{\{\d+\}\})\s*(\{\{\d+\}\})",
            lambda match: match.group(1) + connector + match.group(2),
            text,
        )
        if updated == text:
            break
        text = updated

    text = text.strip()
    if text and _body_edge_is_variable(text, "start"):
        text = prefix + text.lstrip()
    if text and _body_edge_is_variable(text, "end"):
        text = re.sub(r"[.!?।]+$", "", text.rstrip()).rstrip() + suffix

    text = re.sub(r"[ ]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ ]+\n", "\n", text).strip()

    variables = []
    for token in re.findall(r"\{\{\d+\}\}", text):
        if token not in variables:
            variables.append(token)
    return text, variables


def _normalize_ai_template_variants(data, template_category, template_language="English"):
    variants = data.get("variants", []) if isinstance(data, dict) else []
    used_names = set()
    for index, variant in enumerate(variants):
        buttons = _normalize_ai_template_buttons(
            variant.get("buttons", variant.get("button", [])), template_category
        )
        variant["buttons"] = buttons
        # Kept for backward compatibility: plain list of button labels
        variant["button"] = [b["text"] for b in buttons]
        variant["name"] = _normalize_template_name(variant.get("name"), index, used_names)
        message, variables = _normalize_template_message(
            variant.get("message", ""), template_language
        )
        variant["message"] = message
        variant["variables"] = variables
        # Text headers cannot carry emojis, markup, or newlines. This generator
        # keeps the header type as Text and puts formatted copy in the body.
        variant["template_header"] = "Text"
    return {"variants": variants}


class GenerateAITemplateView(APIView):
    @swagger_auto_schema(
        operation_description="Generate a WhatsApp template using AI",
        manual_parameters=[
            openapi.Parameter(
                'Authorization',
                openapi.IN_HEADER,
                description="Bearer token",
                type=openapi.TYPE_STRING,
                required=True
            ),
        ],
        request_body=openapi.Schema(
            type=openapi.TYPE_OBJECT,
            properties={
                'templateCategory': openapi.Schema(type=openapi.TYPE_STRING),
                'templateLanguage': openapi.Schema(type=openapi.TYPE_STRING),
                'optimizationChoice': openapi.Schema(type=openapi.TYPE_STRING),
                'includeEmojis': openapi.Schema(type=openapi.TYPE_BOOLEAN),
                'mood': openapi.Schema(type=openapi.TYPE_STRING),
                'style': openapi.Schema(type=openapi.TYPE_STRING),
                'prompt': openapi.Schema(type=openapi.TYPE_STRING),
            },
            required=['templateCategory', 'templateLanguage', 'optimizationChoice', 'includeEmojis', 'mood', 'style', 'prompt']
        ),
        responses={
            200: openapi.Response('Success', openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    'status': openapi.Schema(type=openapi.TYPE_STRING),
                    'message': openapi.Schema(type=openapi.TYPE_STRING),
                }
            )),
            401: 'Unauthorized',
            500: 'Internal Server Error'
        }
    )
    @token_required
    def post(self, request, current_user_id=None, current_user_email=None):
        db = MongoDB()
        try:
            payload = request.data
            print(f"payload: {payload}")
        except Exception:
            payload = {}

        if len(payload) == 0:
            return JsonResponse({
                'message': 'payload is missing'
            }, status=status.HTTP_400_BAD_REQUEST)

        customers = db.find_document('users', {
            '_id': ObjectId(current_user_id),
            "status" : "active"
        })

        if not customers:
            return JsonResponse({
                'message': 'No customers found'
            }, status=status.HTTP_404_NOT_FOUND)

        if float(customers.get("default_credit", 0)) < 10:
            return JsonResponse({
                'message': 'Insufficient credits',
                'credits': float(customers.get("default_credit", 0))
            }, status=status.HTTP_400_BAD_REQUEST)

        system_prompt = (
            "You are a WhatsApp Business template generator.\n\n"
            "Return EXACTLY 3 variants as VALID JSON (no markdown, no extra text).\n\n"
            "Output format must be a JSON object with a \"variants\" array of 3 objects. Each object MUST have:\n"
            '- "index": 0, 1, 2\n'
            '- "name": short template name (lowercase letters, numbers and underscores only)\n'
            '- "message": generated WhatsApp message text\n'
            '- "buttons": array of 0-4 button objects (see BUTTONS below)\n'
            '- "template_header": always the string "Text"\n'
            '- "variables": array of 0-5 variables used in the message (strings like "{{1}}")\n\n'
            "BUTTONS - each button object MUST have all of these keys:\n"
            '- "type": one of "QUICK_REPLY", "MARKETING_OPT_OUT", "URL", "PHONE_NUMBER", "COPY_CODE"\n'
            '- "text": button label, max 25 characters, no variables\n'
            '- "url": website URL for type URL, otherwise ""\n'
            '- "phone_number": phone number with country code (e.g. "+919876543210") for type PHONE_NUMBER, otherwise ""\n'
            '- "offer_code": coupon/offer code (max 15 characters) for type COPY_CODE, otherwise ""\n'
            "Button types:\n"
            "- QUICK_REPLY: custom quick reply the customer taps to respond (e.g. \"Interested\", \"Tell me more\").\n"
            "- MARKETING_OPT_OUT: lets customers stop marketing messages. text MUST be \"Stop promotions\". "
            "Only for MARKETING templates, max 1.\n"
            "- URL: \"Visit website\" call-to-action (e.g. \"Shop Now\"). Max 2.\n"
            "- PHONE_NUMBER: \"Call Phone Number\" call-to-action (e.g. \"Call Us\"). Max 1.\n"
            "- COPY_CODE: \"Copy offer code\" button. text MUST be \"Copy offer code\". Max 1. "
            "When used, do not also put the code as a variable in the message.\n"
            "Button rules:\n"
            "- Pick button types that fit the message and optimizationChoice: prefer URL / COPY_CODE / PHONE_NUMBER for "
            "\"Click Rate\" and QUICK_REPLY for \"Reply Rate\".\n"
            "- Never invent URLs, phone numbers or offer codes. Use them only if given in userPrompt; otherwise leave that field \"\".\n"
            "- Variants should use different button combinations where it makes sense.\n\n"
            "MESSAGE FORMATTING (mandatory — this is how the message must look in WhatsApp):\n"
            "- Write a short multi-line message, never one flat paragraph.\n"
            "- Use real line breaks. Separate the hook, the offer, and the CTA with one blank line.\n"
            "- Never use more than two newline characters in a row, and never more than four spaces in a row.\n"
            "- Use only WhatsApp formatting characters in the body:\n"
            "  *bold* for the headline, the discount or key number, and the date or deadline.\n"
            "  _italic_ for at most one short supporting phrase.\n"
            "- Do NOT use markdown headings (#), HTML, **double asterisks**, or bullet lists.\n"
            "- Put the emoji on the headline line of the body only. Do not scatter emojis through the body.\n"
            "- Follow this shape exactly:\n"
            "  *Headline* <emoji if allowed>\n"
            "  <blank line>\n"
            "  Offer sentence with the key detail in *bold*.\n"
            "  <blank line>\n"
            "  Short CTA sentence with any variable in the middle of the sentence.\n"
            "Example message value:\n"
            "\"*Diwali special* 🪔\\n\\nEnjoy *20% off* on all items until *30 Nov*.\\n\\nUse code {{1}} at checkout today.\"\n\n"
            "FORMATTING AND VARIABLE RULES (mandatory):\n"
            "- Naming: template name uses only lowercase letters, numbers, and underscores. "
            "It must start with a letter and be unique across the 3 variants.\n"
            "- Language: write the message and custom button labels in templateLanguage. "
            "Use correct spelling and grammar. Keep the fixed labels \"Stop promotions\" and "
            "\"Copy offer code\" in English.\n"
            "- Placeholders: use sequential variables starting at {{1}}, then {{2}}, {{3}}, up to {{5}}. "
            "Do not skip numbers. The same number may repeat when it is the same value.\n"
            "- Do not place variables next to each other. Put real words between them.\n"
            "- Do not start or end the body with a variable. Surround every variable with clear text "
            "so a reviewer can tell what will be inserted. Never leave a variable on its own line.\n"
            "- A variable contains only the number. Do not put newlines, spaces, or the symbols #, $, or % inside {{ }}.\n"
            "- If a detail is missing (name, coupon, date, link), use the next placeholder instead of inventing it.\n"
            "- Headers: template_header is always \"Text\". Do not invent header text. "
            "Text headers cannot contain emojis, formatting markup, or newlines, so keep those only in the body. "
            "Do not request an image, video, or document header, because those need a sample media file.\n\n"
            "COMPLIANCE AND QUALITY (mandatory):\n"
            "- Write only for people who have already opted in. Do not include opt-in asks, threats, "
            "or pressure aimed at people who have not consented.\n"
            "- Never include abusive, threatening, hateful, deceptive, or restricted content. "
            "Do not promote drugs, weapons, tobacco, adult content, gambling, or other regulated goods.\n"
            "- Keep the copy specific, accurate, and easy to read. No ALL CAPS, no repeated punctuation, "
            "and no vague spam. Low-quality or spammy wording can cause Meta to pace or block delivery.\n\n"
            "Rules:\n"
            "- Output ONLY JSON.\n"
            "- Each variant must be different in hook and CTA, and every variant must follow the rules above.\n"
            "- MARKETING: 3 short blocks (hook, offer, CTA), about 4–7 lines including blank lines.\n"
            "- UTILITY: clear and concise, same line-break formatting, no MARKETING_OPT_OUT.\n"
            "- If includeEmojis=true, use 1 emoji on the body headline; if false, use none.\n"
            "- Match mood and style in the wording. Keep the line breaks and *bold* either way.\n"
            "- Do not use any variables in button text."
        )

        user_prompt = (
            f"templateCategory: {payload.get('templateCategory','MARKETING')}\n"
            f"templateLanguage: {payload.get('templateLanguage','English')}\n"
            f"optimizationChoice: {payload.get('optimizationChoice','Click Rate')}\n"
            f"includeEmojis: {payload.get('includeEmojis', True)}\n"
            f"mood: {payload.get('mood','None')}\n"
            f"style: {payload.get('style','None')}\n"
            f"userPrompt: {payload.get('prompt','')}\n"
            "Write every message in templateLanguage, with WhatsApp *bold* and blank lines between sections.\n"
            "Follow the variable, spacing, header, and compliance rules from the system instructions.\n"
        )
        try:
            resp = client.responses.create(
                model="gpt-5-mini",
                reasoning={"summary": "auto"},
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "whatsapp_template_variants",
                        "strict": False,
                        "schema": {
                            "type": "object",
                            "properties": {
                                "variants": {
                                    "type": "array",
                                    "minItems": 3,
                                    "maxItems": 3,
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "required": ["index", "name", "message", "buttons", "template_header", "variables"],
                                        "properties": {
                                            "index": {"type": "integer", "minimum": 0, "maximum": 2},
                                            "name": {"type": "string"},
                                            "message": {"type": "string"},
                                            "buttons": {
                                                "type": "array",
                                                "minItems": 0,
                                                "maxItems": 4,
                                                "items": {
                                                    "type": "object",
                                                    "additionalProperties": False,
                                                    "required": ["type", "text", "url", "phone_number", "offer_code"],
                                                    "properties": {
                                                        "type": {
                                                            "type": "string",
                                                            "enum": list(AI_TEMPLATE_BUTTON_TYPES),
                                                        },
                                                        "text": {"type": "string"},
                                                        "url": {"type": "string"},
                                                        "phone_number": {"type": "string"},
                                                        "offer_code": {"type": "string"},
                                                    },
                                                },
                                            },
                                            "template_header": {"type": "string", "enum": ["Text"]},
                                            "variables": {
                                                "type": "array",
                                                "items": {"type": "string"},
                                                "minItems": 0,
                                                "maxItems": 5,
                                            },
                                        },
                                    },
                                }
                            },
                            "required": ["variants"],
                            "additionalProperties": False,
                        },
                    },
                },
                input=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )

            # Prefer the convenience accessor when available.
            full_text = ""
            try:
                full_text = resp.output_text or ""
            except Exception:
                full_text = ""

            # Directly use the sample response from OpenAI as the normalized output
            normalized = json.loads(full_text)
            normalized = _normalize_ai_template_variants(
                normalized,
                str(payload.get('templateCategory', 'MARKETING')).upper(),
                str(payload.get('templateLanguage', 'English')),
            )
            response_data = {
                'status': 'success',
                'message': 'WhatsApp template generated successfully',
                'data': normalized
            }
            db.update_document(
                collection_name="users",
                query={"_id": ObjectId(current_user_id)},
                update_data={
                    "default_credit": float(customers.get("default_credit", 0)) - 10
                }
            )
            return JsonResponse(response_data, safe=False, status=status.HTTP_200_OK)
        except Exception as e:
            return JsonResponse({"message": str(e)}, safe=False, status=status.HTTP_500_INTERNAL_SERVER_ERROR)