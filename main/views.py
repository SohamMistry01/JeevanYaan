from django.shortcuts import render, redirect
from django.contrib.auth import login, logout, authenticate
from django.contrib import messages
from .models import UserProfile, ModulesControl, UserModuleUsage
from django.utils import timezone
from django.contrib.auth.models import Group
import os


def _create_pdf_response(content, filename):
    """Import PDF dependencies only when a user requests a download."""
    from django.http import HttpResponse
    from main.utils.pdf_generator import create_pdf_bytes

    response = HttpResponse(create_pdf_bytes(content), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

# -------------------
# REGISTER USER (Using RegistrationForm)
# -------------------
def register_user(request):
    # Forms are only needed for the registration endpoint.
    from .forms import RegistrationForm

    if request.method == 'POST':
        form = RegistrationForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.set_password(form.cleaned_data['password'])  # hash password
            user.save()
            messages.success(request, "Registration successful! Please login.")
            return redirect('login')
        else:
            for error in form.errors.values():
                messages.error(request, error)
    else:
        form = RegistrationForm()
    return render(request, 'register.html', {'form': form})


# -------------------
# LOGIN USER
# -------------------
def login_user(request):
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            messages.success(request, f"Welcome back, {user.first_name}!")
            return redirect('home')
        else:
            messages.error(request, "Invalid username or password.")
            return redirect('login')
    return render(request, 'login.html')


def get_thought_of_the_day(request):
    """Returns a generated thought, caching it in the user's session."""
    from django.http import JsonResponse
    
    # 1. Check if the thought is already saved in the current session
    if 'thought_of_the_day' in request.session:
        return JsonResponse({'thought': request.session['thought_of_the_day']})

    # 2. If not found in session, generate a new one
    thought = "The best way to predict the future is to create it." # Fallback
    
    try:
        groq_api_key = os.getenv("GROQ_API_KEY")
        if groq_api_key:
            # LangChain is expensive to import; load it only for this API request.
            from langchain_groq import ChatGroq

            llm = ChatGroq(model="openai/gpt-oss-safeguard-20b", api_key=groq_api_key) 
            result = llm.invoke(
                "Generate a random thought of the day on a career or health topic. Just include the thought in your response and nothing else."
            )
            thought = result.content
            
            # 3. Save the newly generated thought to the session dictionary
            request.session['thought_of_the_day'] = thought
            
    except Exception as e:
        print(f"Error generating thought of the day: {e}")
        
    return JsonResponse({'thought': thought})


# -------------------
# HOME PAGE
# -------------------
def home_new(request):
    # 1. Authentication Check
    if not request.user.is_authenticated:
        return redirect('login')
        
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    
    # 2. Calculate Dynamic Daily Limits
    tools = [
        'career_planner', 
        'roadmap_creator', 
        'notes_assistant', 
        'quiz_maker', 
        'research_agent', 
        'news_portal', 
        'resume_scanner', 
        'mental_health_analyzer'
    ]
    
    # Default all limits to 'Unlimited'
    limits = {tool: 'Unlimited' for tool in tools}
    
    # Fetch user groups
    user_groups = request.user.groups.all()
    
    # Fallback to default group if user has no assigned role
    if not user_groups.exists():
        default_group, _ = Group.objects.get_or_create(name='External Users')
        request.user.groups.add(default_group)
        user_groups = [default_group]

    today = timezone.now().date()

    for tool in tools:
        # Check if there is a limit defined in ModulesControl for this tool and user's role(s)
        tool_limits = ModulesControl.objects.filter(name_of_module=tool, role__in=user_groups)
        
        if tool_limits.exists():
            # Get the highest limit available to the user (if they belong to multiple groups)
            max_limit = max([limit.daily_limit for limit in tool_limits])
            
            # Fetch today's usage count for this tool
            usage_record = UserModuleUsage.objects.filter(
                user=request.user, 
                module_name=tool, 
                date=today
            ).first()
            
            used = usage_record.usage_count if usage_record else 0
            
            # Calculate remaining (ensure it doesn't drop below 0)
            remaining = max(0, max_limit - used)
            
            # Update the dictionary with the numerical remaining value
            limits[tool] = remaining

    # 3. Pass the data into the context
    context = {
        'profile': profile,
        'limits': limits  # Passes the dynamic limits dictionary to the template
    }
    
    return render(request, 'home.html', context)

def home_companion(request):
    if not request.user.is_authenticated:
        return redirect('login')
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    return render(request, 'companion.html', {'profile': profile})

# -------------------
# LOGOUT
# -------------------
def logout_user(request):
    logout(request)
    messages.info(request, "You have been logged out successfully.")
    return redirect('login')

# -------------------
# TOOL: CAREER PLANNER
# -------------------
def career_planner_view(request):
    result = None
    # 1. Fetch Profile Data for Autofill
    profile_data = {
        'name': request.user.first_name or request.user.username,
        'career': '',
        'education': '',
        'year': '',
        'skills': ''
    }
    if request.user.is_authenticated:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        profile_data['career'] = profile.career_goals if profile.career_goals else ''
        profile_data['education'] = f"{profile.education_level or ''} {profile.degree_name or ''}".strip()
        # Combine status and experience for a richer AI context
        status = profile.current_status or ''
        exp = f"({profile.years_of_experience} years exp)" if profile.years_of_experience else ""
        profile_data['year'] = f"{status} {exp}".strip()
        profile_data['skills'] = profile.skills if profile.skills else ''
    # 2. Handle Form Submission
    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'career_planner')
        if not can_use:
            messages.error(request, limit_context)
            return redirect('career_planner')         
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'career_plan.pdf')
                except Exception as e:
                    print(f"PDF Error: {e}")
        name = request.POST.get('name')
        career = request.POST.get('career')
        education = request.POST.get('education')
        year = request.POST.get('year')
        skills = request.POST.get('skills')
        if all([name, career, education, year, skills]):
            # Call the utility function
            from main.utils.career_planner import get_career_plan

            result = get_career_plan(name, career, education, year, skills)
            if limit_context is not None: # None means unlimited
                limit_context.usage_count += 1
                limit_context.save()
    context = {
        'result': result,
        'profile_data': profile_data # Pass the data to the frontend
    }
    return render(request, 'tools/career_planner.html', context)

# -------------------
# TOOL: MENTAL HEALTH ANALYZER
# -------------------
def mental_health_analyzer_view(request):
    result = None
    
    # Pre-defined options for dropdowns
    options = {
        'genders': ['Female', 'Male', 'Non-binary', 'Prefer not to say'],
        'occupations': ['Engineering', 'Education', 'Finance', 'IT', 'Sales', 'Healthcare', 'Other'],
        'countries': ['USA', 'Canada', 'UK', 'Australia', 'Germany', 'India', 'Other'],
        'stress_levels': ['Low', 'Medium', 'High'],
        'diet_qualities': ['Healthy', 'Average', 'Unhealthy'],
        'smoking_habits': ['Non-Smoker', 'Regular Smoker', 'Heavy Smoker'],
        'alcohol_consumptions': ['Non-Drinker', 'Regular Drinker', 'Heavy Drinker']
    }

    # 1. Set default values for the first time the page loads
    user_data = {
        'age': 30, 'work_hours': 40, 'social_media': 2.0, 'sleep_hours': 7.0, 'physical_activity': 3,
        'gender': '', 'occupation': '', 'country': '', 'stress_level': '', 
        'diet_quality': '', 'smoking_habit': '', 'alcohol_consumption': ''
    }

    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'mental_health_analyzer')
        if not can_use:
            messages.error(request, limit_context)
            return redirect('mental_health_analyzer')
        
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'mental_health_analysis.pdf')
                except Exception as e:
                    print(f"PDF Error: {e}")

        try:
            # 2. Capture the exact values submitted by the user
            user_data = {
                'age': request.POST.get('age', 30),
                'work_hours': request.POST.get('work_hours', 40),
                'social_media': request.POST.get('social_media', 2.0),
                'gender': request.POST.get('gender'),
                'occupation': request.POST.get('occupation'),
                'country': request.POST.get('country'),
                'sleep_hours': request.POST.get('sleep_hours', 7.0),
                'physical_activity': request.POST.get('physical_activity', 3),
                'stress_level': request.POST.get('stress_level'),
                'diet_quality': request.POST.get('diet_quality'),
                'smoking_habit': request.POST.get('smoking_habit'),
                'alcohol_consumption': request.POST.get('alcohol_consumption')
            }
            
            # Format data for the ML model
            data = {
                'Age': int(user_data['age']),
                'Gender': user_data['gender'],
                'Occupation': user_data['occupation'],
                'Country': user_data['country'],
                'Stress_Level': user_data['stress_level'],
                'Sleep_Hours': float(user_data['sleep_hours']),
                'Work_Hours': int(user_data['work_hours']),
                'Physical_Activity_Hours': int(user_data['physical_activity']),
                'Social_Media_Usage': float(user_data['social_media']),
                'Diet_Quality': user_data['diet_quality'],
                'Smoking_Habit': user_data['smoking_habit'],
                'Alcohol_Consumption': user_data['alcohol_consumption']
            }
            
            from main.utils.mental_health_analyzer import get_mental_health_analysis

            result = get_mental_health_analysis(data)
            
            if limit_context is not None:
                limit_context.usage_count += 1
                limit_context.save()
            
        except ValueError as e:
            pass

    context = {
        'result': result,
        'user_data': user_data,  # 3. Pass user data to the template
        **options
    }
    return render(request, 'tools/mental_health_analyzer.html', context)

# -------------------
# TOOL: QUIZ MAKER
# -------------------
def quiz_maker_view(request):
    # Initialize session keys if they don't exist
    if 'quiz_stage' not in request.session:
        request.session['quiz_stage'] = 'config' # config, taking, results
    
    context = {}

    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'quiz_maker')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('quiz_maker')

        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'quiz_result.pdf')
                except Exception as e:
                    # In production, handle gracefully. For now, print error.
                    print(f"PDF Error: {e}")

        action = request.POST.get('action')

        # --- ACTION: GENERATE QUIZ ---
        if action == 'generate':
            subject = request.POST.get('subject')
            topic = request.POST.get('topic')
            subtopic = request.POST.get('subtopic')
            difficulty = request.POST.get('difficulty')
            num_questions = int(request.POST.get('num_questions', 5))

            if subject and topic:
                from main.utils.quiz_maker import generate_quiz_data

                quiz_data = generate_quiz_data(subject, topic, subtopic, difficulty, num_questions)
                if quiz_data:
                    # Store data in session to persist across requests
                    request.session['quiz_data'] = quiz_data
                    request.session['quiz_meta'] = {'topic': topic, 'difficulty': difficulty}
                    request.session['quiz_stage'] = 'taking'
                    return redirect('quiz_maker') # Redirect to avoid form resubmission issues

        # --- ACTION: SUBMIT ANSWERS ---
        elif action == 'submit':
            quiz_data = request.session.get('quiz_data', [])
            user_answers = {}
            score = 0
            incorrect_questions = []

            for i, q in enumerate(quiz_data):
                # Get the selected option (e.g., 'Option A Text')
                selected_option_text = request.POST.get(f'q_{i}') 
                user_answers[i] = selected_option_text
                
                correct_option_key = q['answer'] # 'A', 'B', etc.
                correct_option_text = q['options'].get(correct_option_key)

                if selected_option_text == correct_option_text:
                    score += 1
                else:
                    incorrect_questions.append({
                        "question_text": q['question'],
                        "user_answer": selected_option_text if selected_option_text else "No Answer",
                        "correct_answer": correct_option_text
                    })

            # Generate explanations if there are errors
            difficulty = request.session.get('quiz_meta', {}).get('difficulty', 'Beginner')
            from main.utils.quiz_maker import generate_explanations

            explanations = generate_explanations(incorrect_questions, difficulty)

            # Save results to session
            request.session['quiz_results'] = {
                'score': score,
                'total': len(quiz_data),
                'percentage': (score / len(quiz_data)) * 100 if quiz_data else 0,
                'user_answers': user_answers,
                'incorrect_questions': incorrect_questions,
                'explanations': explanations
            }
            request.session['quiz_stage'] = 'results'
            if limit_context is not None: # None means unlimited
                limit_context.usage_count += 1
                limit_context.save()
            return redirect('quiz_maker')

        # --- ACTION: NEW QUIZ ---
        elif action == 'reset':
            # Clear specific session keys
            keys_to_delete = ['quiz_data', 'quiz_meta', 'quiz_results', 'quiz_stage']
            for key in keys_to_delete:
                if key in request.session:
                    del request.session[key]
            if limit_context is not None: # None means unlimited
                limit_context.usage_count += 1
                limit_context.save()
            return redirect('quiz_maker')

    # --- PREPARE CONTEXT BASED ON STAGE ---
    context['stage'] = request.session.get('quiz_stage', 'config')
    
    if context['stage'] == 'taking':
        context['quiz_data'] = request.session.get('quiz_data')
        context['meta'] = request.session.get('quiz_meta')
        
    elif context['stage'] == 'results':
        context['quiz_data'] = request.session.get('quiz_data')
        context['results'] = request.session.get('quiz_results')

    return render(request, 'tools/quiz_maker.html', context)

# -------------------
# TOOL: RESEARCH AGENT
# -------------------
def research_agent_view(request):
    result = None
    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'research_agent')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('research_agent')
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'research_report.pdf')
                except Exception as e:
                    # In production, handle gracefully. For now, print error.
                    print(f"PDF Error: {e}")

        topic = request.POST.get('topic')
        if topic:
            from main.utils.research_agent import get_research_summary

            result = get_research_summary(topic)
            if limit_context is not None: # None means unlimited
                limit_context.usage_count += 1
                limit_context.save()
    
    return render(request, 'tools/research_agent.html', {'result': result})


def research_agent_stream_view(request):
    """Stream research agent progress, sources, and summary tokens as NDJSON."""
    import json
    from django.http import JsonResponse, StreamingHttpResponse

    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)

    from main.utils.rate_limiter import check_and_get_limit

    can_use, limit_context = check_and_get_limit(request.user, 'research_agent')
    if not can_use:
        status_code = 401 if not request.user.is_authenticated else 429
        return JsonResponse({'error': limit_context}, status=status_code)

    topic = (request.POST.get('topic') or '').strip()
    if not topic:
        return JsonResponse({'error': 'Please enter a research topic.'}, status=400)

    from main.utils.research_agent import stream_research_summary

    def event_stream():
        try:
            for event in stream_research_summary(topic):
                if event.get('type') == 'done' and limit_context is not None:
                    limit_context.usage_count += 1
                    limit_context.save()
                yield json.dumps(event) + '\n'
        except Exception as e:
            yield json.dumps({'type': 'error', 'message': f'An error occurred during the research process: {str(e)}'}) + '\n'

    response = StreamingHttpResponse(
        event_stream(),
        content_type='application/x-ndjson; charset=utf-8'
    )
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response

# -------------------
# TOOL: RESUME SCANNER
# -------------------
def resume_scanner_view(request):
    result = None
    
    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'resume_scanner')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('resume_scanner')

        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'resume_report.pdf')
                except Exception as e:
                    # In production, handle gracefully. For now, print error.
                    print(f"PDF Error: {e}")

        name = request.POST.get('name')
        uploaded_file = request.FILES.get('resume_file')

        if name and uploaded_file:
            # 1. Save file temporarily
            from django.core.files.storage import FileSystemStorage

            fs = FileSystemStorage()
            # Ensure the filename is safe and unique
            filename = fs.save(uploaded_file.name, uploaded_file)
            file_path = fs.path(filename)

            try:
                # 2. Process the file
                from main.utils.resume_scanner import analyze_resume

                result = analyze_resume(name, file_path)
                if limit_context is not None: # None means unlimited
                    limit_context.usage_count += 1
                    limit_context.save()
            except Exception as e:
                result = f"Error processing file: {e}"
            finally:
                # 3. Cleanup: Delete the file after processing
                if os.path.exists(file_path):
                    os.remove(file_path)
        else:
            # You might want to handle missing fields with a message
            pass

    return render(request, 'tools/resume_scanner.html', {'result': result})

# -------------------
# TOOL: ROADMAP GENERATOR
# -------------------
def roadmap_creator_view(request):
    result = None
    domain = ""
    
    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'roadmap_creator')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('roadmap_creator')
        
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'roadmap.pdf')
                except Exception as e:
                    # In production, handle gracefully. For now, print error.
                    print(f"PDF Error: {e}")

        domain = request.POST.get('domain')
        if domain:
            from main.utils.roadmap_creator import get_roadmap

            result = get_roadmap(domain)
            if limit_context is not None: # None means unlimited
                if result and not result.startswith("Error") and not result.startswith("An error occurred"):
                    limit_context.usage_count += 1
                    limit_context.save()
    
    return render(request, 'tools/roadmap_creator.html', {'result': result, 'domain': domain})

# -------------------
# TOOL: NOTES ASSISTANT
# -------------------
def notes_assistant_view(request):
    result = None
    user_intent = "summary"
    custom_instruction = ""

    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'notes_assistant')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('notes_assistant')
        # --- Handle PDF Download ---
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'notes_assistant_report.pdf')
                except Exception as e:
                    print(f"PDF Error: {e}")

        # --- Handle Processing ---
        else:
            uploaded_files = request.FILES.getlist('files')
            user_intent = request.POST.get('user_intent', 'summary')
            custom_instruction = request.POST.get('custom_instruction', '')

            if not uploaded_files:
                result = "Please upload at least one file."
            elif len(uploaded_files) > 5:
                result = "⚠️ You can upload a maximum of 5 files at a time."
            else:
                try:
                    # Extract text from files
                    from main.utils.notes_assistant import process_uploaded_files, run_notes_pipeline

                    file_contents = process_uploaded_files(uploaded_files)
                    
                    if not file_contents:
                        result = "⚠️ Could not extract text from the uploaded files. Please check if they are valid .txt, .pdf, or .docx files."
                    else:
                        # Run the LangGraph Pipeline
                        result = run_notes_pipeline(file_contents, user_intent, custom_instruction)
                        if limit_context is not None: # None means unlimited
                            limit_context.usage_count += 1
                            limit_context.save()
                except Exception as e:
                    result = f"An error occurred during processing: {str(e)}"

    return render(request, 'tools/notes_assistant.html', {
        'result': result,
        'user_intent': user_intent,
        'custom_instruction': custom_instruction
    })


def notes_assistant_stream_view(request):
    """Stream notes assistant progress and final markdown tokens as NDJSON."""
    import json
    from django.http import JsonResponse, StreamingHttpResponse

    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)

    from main.utils.rate_limiter import check_and_get_limit

    can_use, limit_context = check_and_get_limit(request.user, 'notes_assistant')
    if not can_use:
        status_code = 401 if not request.user.is_authenticated else 429
        return JsonResponse({'error': limit_context}, status=status_code)

    uploaded_files = request.FILES.getlist('files')
    user_intent = request.POST.get('user_intent', 'summary')
    custom_instruction = request.POST.get('custom_instruction', '')

    if not uploaded_files:
        return JsonResponse({'error': 'Please upload at least one file.'}, status=400)
    if len(uploaded_files) > 5:
        return JsonResponse({'error': 'You can upload a maximum of 5 files at a time.'}, status=400)

    try:
        from main.utils.notes_assistant import process_uploaded_files, stream_notes_pipeline

        # Extract text synchronously before returning StreamingHttpResponse so
        # Django temporary uploaded files are already read before streaming begins.
        file_contents = process_uploaded_files(uploaded_files)
    except Exception as e:
        return JsonResponse({'error': f'An error occurred during file extraction: {str(e)}'}, status=500)

    if not file_contents:
        return JsonResponse(
            {'error': 'Could not extract text from the uploaded files. Please check if they are valid .txt, .pdf, or .docx files.'},
            status=400
        )

    def event_stream():
        try:
            for event in stream_notes_pipeline(file_contents, user_intent, custom_instruction):
                if event.get('type') == 'done' and limit_context is not None:
                    limit_context.usage_count += 1
                    limit_context.save()
                yield json.dumps(event) + '\n'
        except Exception as e:
            yield json.dumps({'type': 'error', 'message': f'An error occurred during processing: {str(e)}'}) + '\n'

    response = StreamingHttpResponse(
        event_stream(),
        content_type='application/x-ndjson; charset=utf-8'
    )
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response

# -------------------
# TOOL: NEWS PORTAL 
# -------------------
def news_portal_view(request):
    result = None
    markdown_content = ""
    
    # Pre-defined options for the form
    categories = ["technology", "business", "science", "health", "sports", "politics", "general"]
    time_filters = ["daily", "weekly", "monthly"]
    
    if request.method == 'POST':
        from main.utils.rate_limiter import check_and_get_limit

        can_use, limit_context = check_and_get_limit(request.user, 'news_portal')
        if not can_use:
            # limit_context contains the error message
            messages.error(request, limit_context)
            # Redirect back to the same page so they see the error
            return redirect('news_portal')

        # Handle PDF Download
        if 'download_pdf' in request.POST:
            content = request.POST.get('pdf_content', '')
            if content:
                try:
                    return _create_pdf_response(content, 'news_report.pdf')
                except Exception as e:
                    print(f"PDF Error: {e}")
                    messages.error(request, "Failed to generate PDF.")
                    return redirect('news_portal')
        
        # Handle News Generation
        try:
            category = request.POST.get('category')
            time_filter = request.POST.get('time_filter')
            limit = int(request.POST.get('limit', 5))
            
            if category and time_filter:
                from main.utils.news_portal import NewsRequest, get_top_news

                req = NewsRequest(
                    category=category,
                    time_filter=time_filter,
                    limit=limit
                )
                
                # Fetch News
                response_dict = get_top_news(req)
                
                if "error" in response_dict:
                    result = {"error": response_dict["error"]}
                else:
                    result = response_dict["data"]
                    markdown_content = response_dict["markdown"]
                    if limit_context is not None: # None means unlimited
                        limit_context.usage_count += 1
                        limit_context.save()

        except Exception as e:
            result = {"error": f"An unexpected error occurred: {str(e)}"}

    context = {
        'result': result,
        'pdf_content': markdown_content,
        'categories': categories,
        'time_filters': time_filters
    }
    return render(request, 'tools/news_portal.html', context)



