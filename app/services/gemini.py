import requests
import json
import re
import threading
from flask import current_app

GENERATION_MODEL_NAME = "gemini-3.1-flash-lite"
_thread_local = threading.local()

def reset_usage_metadata():
    _thread_local.usage_accumulator = None

def _to_int_if_numeric(val):
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return int(val)
    return None

def record_usage_metadata(meta):
    acc = getattr(_thread_local, 'usage_accumulator', None)
    if not isinstance(acc, dict):
        acc = {
            'promptTokenCount': None,
            'candidatesTokenCount': None,
            'totalTokenCount': None,
            'call_count': 0
        }
    acc['call_count'] += 1
    if isinstance(meta, dict):
        field_aliases = [
            ('promptTokenCount', ('promptTokenCount', 'prompt_token_count')),
            ('candidatesTokenCount', ('candidatesTokenCount', 'candidates_token_count')),
            ('totalTokenCount', ('totalTokenCount', 'total_token_count')),
        ]
        for canonical, keys in field_aliases:
            raw_val = None
            for k in keys:
                if meta.get(k) is not None:
                    raw_val = meta.get(k)
                    break
            num = _to_int_if_numeric(raw_val)
            if num is not None:
                acc[canonical] = (acc[canonical] or 0) + num
    _thread_local.usage_accumulator = acc

def get_last_usage_metadata():
    return getattr(_thread_local, 'usage_accumulator', None)

def set_last_usage_metadata(meta):
    reset_usage_metadata()
    if meta is not None:
        record_usage_metadata(meta)

def _call_gemini(prompt, is_json=False):
    api_key = current_app.config['GEMINI_API_KEY']
    if not api_key:
        current_app.logger.warning("Gemini API key is not configured.")
        return None

    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}]
    }
    
    if is_json:
        body["generationConfig"] = {"responseMimeType": "application/json"}
    
    try:
        response = requests.post(url, json=body, headers={
            'Content-Type': 'application/json',
            'x-goog-api-key': api_key
        }, timeout=180)
        response.raise_for_status()
        result = response.json()
        record_usage_metadata(result.get('usageMetadata'))
        candidates = result.get('candidates') or []
        if not candidates:
            current_app.logger.warning("Gemini response contained no candidates.")
            return None

        content = candidates[0].get('content') or {}
        parts = content.get('parts') or []
        text_parts = [part.get('text', '') for part in parts if part.get('text')]
        if not text_parts:
            current_app.logger.warning("Gemini response contained no text parts.")
            return None

        full_text = "\n".join(text_parts).strip()
        
        # Manually extract JSON if the model wrapped it in markdown code blocks
        if is_json:
            full_text = re.sub(r'```(?:json)?\s*?([\s\S]*?)\s*?```', r'\1', full_text).strip()
            
        return full_text
    except Exception as e:
        current_app.logger.exception("Error calling Gemini API: %s", e)
        return None

def get_dynamic_theme(topic, customization):
    font_list_str = ", ".join(list(current_app.config['SUPPORTED_FONTS'].keys()))
    
    prompt = f"Suggest a visually aesthetic design theme for a document on the topic: '{topic}'.\n"
    prompt += "--- USER INSTRUCTIONS ---\n"
    
    if customization.get('context'):
        prompt += f"Context: {customization['context']}\n"
    
    if customization.get('theme_base') and customization['theme_base'] != 'ai_choice':
        prompt += f"Desired theme base: {customization['theme_base']}. "
        if customization['theme_base'] == 'dark':
            prompt += "Use a dark background and light text. "
        else:
            prompt += "Use a light background and dark text. "
    
    if customization.get('font_style') == 'serif':
        prompt += "You MUST choose 'Merriweather' for the fonts. "
    else:
        prompt += "You MUST choose fonts from this list: ['Roboto', 'Lato', 'Montserrat']. "
    
    if customization.get('bg_color') != '#FFFFFF':
        prompt += f"The user explicitly wants this background color: {customization['bg_color']}. "
    if customization.get('font_color') != '#333333':
        prompt += f"The user explicitly wants this text color: {customization['font_color']}. "
    if customization.get('accent_color') != '#007BFF':
        prompt += f"The user explicitly wants this accent color: {customization['accent_color']}. "
    
    prompt += "Use all these instructions to create a cohesive theme.\n"
    
    if customization.get('extra_instructions'):
        prompt += f"Other instructions: {customization['extra_instructions']}\n"
    
    prompt += "--- END INSTRUCTIONS ---\n"
    
    prompt += (
        f"Provide the theme strictly in this format (no markdown or extra text):\n"
        f"font-title: [One from {font_list_str}]; font-body: [One from {font_list_str}]; "
        f"font-color-title: #[Hex]; font-color-body: #[Hex]; "
        f"bg-color: #[Hex]; accent-color: #[Hex]; "
        f"layout-style: [centered|left]; background-type: [solid|gradient]"
    )
    
    text = _call_gemini(prompt)
    if not text:
        return {}
        
    theme_data = {}
    for item in text.split(";"):
        if ":" in item:
            key, val = item.split(":", 1)
            theme_data[key.strip()] = val.strip()
    
    # User overrides
    if customization.get('bg_color') != '#FFFFFF':
        theme_data['bg-color'] = customization['bg_color']
    if customization.get('font_color') != '#333333':
        theme_data['font-color-body'] = customization['font_color']
        theme_data['font-color-title'] = customization['accent_color']
    if customization.get('accent_color') != '#007BFF':
        theme_data['accent-color'] = customization['accent_color']

    # Sanitize theme data with strict WCAG contrast safeguards to prevent low visibility or white-on-white text
    from app.utils.colors import is_dark_color, ensure_contrast
    bg = theme_data.get('bg-color', '#FFFFFF')
    title_c = theme_data.get('font-color-title', '#111827')
    body_c = theme_data.get('font-color-body', '#374151')
    accent_c = theme_data.get('accent-color', '#E8590C')

    is_dark = is_dark_color(bg) or customization.get('theme_base') == 'dark'
    if is_dark:
        bg = bg if is_dark_color(bg) else '#18181B'
        title_c = ensure_contrast(title_c, bg, min_ratio=4.5, dark_fallback='#0F172A', light_fallback='#FFFFFF')
        body_c = ensure_contrast(body_c, bg, min_ratio=4.5, dark_fallback='#334155', light_fallback='#E2E8F0')
    else:
        bg = bg if not is_dark_color(bg) else '#FFFFFF'
        title_c = ensure_contrast(title_c, bg, min_ratio=4.5, dark_fallback='#0F172A', light_fallback='#FFFFFF')
        body_c = ensure_contrast(body_c, bg, min_ratio=4.5, dark_fallback='#334155', light_fallback='#E2E8F0')

    theme_data['bg-color'] = bg
    theme_data['font-color-title'] = title_c
    theme_data['font-color-body'] = body_c
    theme_data['accent-color'] = accent_c

    return theme_data

def _format_rag_block(rag_context):
    if not rag_context:
        return ""
    return (
        "\n--- REFERENCE MATERIAL (from user's uploaded documents) ---\n"
        f"{rag_context}\n"
        "--- END REFERENCE MATERIAL ---\n"
        "IMPORTANT: Base your response primarily on the reference material provided above. "
        "Ground your facts, terminology, questions, and explanations directly in this material.\n\n"
    )

def generate_slide_content(topic, customization, theme_data, rag_context=None):
    image_strategy = customization.get('image_strategy', 'all_slides')
    slide_count = customization.get('slide_count', '5')
    visual_instructions = customization.get('visual_instructions', '')
    
    rag_block = _format_rag_block(rag_context)
    prompt = f"{rag_block}Create a slide-wise presentation on the topic: '{topic}'.\n"
    prompt += "--- USER INSTRUCTIONS ---\n"
    
    if customization.get('context'):
        prompt += f"Context: {customization['context']}\n"
    if customization.get('subtopics'):
        prompt += f"Must cover subtopics: {customization['subtopics']}\n"
    if customization.get('extra_instructions'):
        prompt += f"Other instructions: {customization['extra_instructions']}\n"
    
    prompt += f"The design theme is: {theme_data.get('mood', 'professional')}\n"
    prompt += f"You MUST generate exactly {slide_count} content slides (excluding Intro/Thanks).\n"

    if visual_instructions:
        prompt += "--- IMPORTANT: VISUAL OVERRIDE ---\n"
        prompt += f"The user has provided a strict Visual Plan: '{visual_instructions}'\n"
        prompt += "1. If the plan mentions a specific slide (e.g., 'Slide 1', 'Slide 3'), you MUST use that specific image description for 'image_query'.\n"
        prompt += "2. For slides NOT mentioned in the plan, generate your own relevant 'image_query'.\n"
        prompt += "--------------------------------------\n"
    elif image_strategy == 'all_slides':
        prompt += "For each content slide, suggest a relevant image search query. \n"
    elif image_strategy == 'cover_only':
        prompt += "Suggest an image search query ONLY for the first main content slide. \n"
    else: 
        prompt += "Do NOT suggest any images. \n"
        
    prompt += "--- END INSTRUCTIONS ---\n"
    prompt += "You MUST return ONLY a JSON array of slide objects. Do not include any chat or preamble.\n"
    prompt += "Each object MUST have 'slide_type', 'title', 'points' (an array of strings), and 'image_query' ('none' if no image). \n"
    prompt += "For each content slide, provide 2 to 4 substantive points in 'points'. Format each point as 'Core Concept: Clear, informative explanation' (e.g., 'Glycolysis: Cytoplasmic breakdown of glucose yielding 2 ATP') so it renders into an individual visual card.\n"
    prompt += "Optional layout archetype: You can specify 'layout_style' as one of: 'bento_hero' (1 primary feature card + stacked secondary cards), 'timeline_process' (step-by-step sequence), 'comparison_split' (2-column side-by-side contrast), 'formula_callout' (central hero equation with breakdown), or 'grid_cards' (balanced bento cards).\n"
    prompt += "For mathematical or scientific equations, write them cleanly using standard math symbols or LaTeX notation (e.g., '$$E = mc^2$$', '\\Delta G = \\Delta H - T\\Delta S', 'H_2O').\n"
    
    if customization.get('intro_slide') == 'true':
        prompt += "Start with a 'slide_type': 'intro' slide with just the title. \n"
    prompt += "Follow with the requested number of 'slide_type': 'content' slides. \n"
    if customization.get('thanks_slide') == 'true':
        prompt += "End with a 'slide_type': 'thanks' slide. \n"
    
    prompt += "Example Output Format: [{\"slide_type\": \"intro\", \"title\": \"Topic Name\", \"points\": [], \"image_query\": \"none\"}, ...]"
        
    text = _call_gemini(prompt, is_json=True)
    if not text:
        return []
        
    try:
        return json.loads(text)
    except Exception as e:
        current_app.logger.warning("Error parsing Gemini slide JSON: %s", e)
        return []

def generate_detailed_content(topic, customization, theme_data, rag_context=None):
    image_strategy = customization.get('image_strategy', 'all_slides')
    page_count = customization.get('page_count', '5')
    
    rag_block = _format_rag_block(rag_context)
    prompt = f"{rag_block}Write a comprehensive set of study notes on the topic: '{topic}'.\n"
    prompt += "--- USER INSTRUCTIONS ---\n"
    
    if customization.get('context'):
        prompt += f"Context: {customization['context']}\n"
    if customization.get('subtopics'):
        prompt += f"Major sections to cover: {customization['subtopics']}\n"
    if customization.get('extra_instructions'):
        prompt += f"Other instructions: {customization['extra_instructions']}\n"
        
    prompt += f"Target Length: The user expects approximately {page_count} pages of content. "
    prompt += "Use sufficient depth and examples to reach this volume.\n"

    prompt += "--- FORMATTING RULES (STRICT) ---\n"
    prompt += "1. Use exactly these markdown structures only:\n"
    prompt += "   - '## Title' for main headings\n"
    prompt += "   - '### Title' for sub-headings\n"
    prompt += "   - '* ' for bullet points\n"
    prompt += "   - '> Key Concept: ...' for foundational definitions and mental models\n"
    prompt += "   - '> Exam Tip: ...' or '> Common Misconception: ...' for common traps and mistakes to avoid\n"
    prompt += "   - '> Real-World Application: ...' for industry, engineering, or practical case studies\n"
    prompt += "   - '| Header | Header |' for comparison or summary tables where helpful\n"
    prompt += "   - '**bold**' and '*italic*' for emphasis\n"
    prompt += "   - '```' blocks for code\n"
    prompt += "   - '$$...$$' on its own line for core mathematical equations and formulas\n"
    prompt += "   - For inline scientific notation, use clean math/chemical symbols (e.g., CO_2, H_2O, \\Delta, \\alpha, \\le, \\ge, x^2)\n"
    prompt += "2. DO NOT use '#' (single hash) for headings. Use '##' instead.\n"
    prompt += "3. DO NOT use '####' or more hashes. Stick to ## and ###.\n"
    prompt += "4. DO NOT use horizontal rules (---).\n"
    prompt += "5. DO NOT leave trailing hashes at the end of lines.\n"
    prompt += "6. Write in an authoritative, clear, and direct educational tone like a senior university professor. Avoid generic AI cliché words like 'delve into', 'in today's world', 'crucial role', 'pivotal', or 'a testament to'. Focus on causal mechanics, precise terminology, and clear definitions.\n"
    
    if image_strategy == 'all_slides' or image_strategy == 'cover_only':
        prompt += ("7. Insert visual aid tags on their own lines like this: "
                   "[IMAGE: descriptive search query]\n")
        if image_strategy == 'cover_only':
             prompt += "Do this ONLY ONCE at the very beginning.\n"
    else: 
        prompt += "7. DO NOT include any image tags.\n"
        
    prompt += "--- END INSTRUCTIONS ---\n"
    prompt += "Begin the notes now:"
    
    return _call_gemini(prompt)

def _validate_quiz_items(data, total_dropped_label="quiz"):
    if not isinstance(data, list):
        current_app.logger.warning(
            "Expected list from Gemini %s JSON, got %s",
            total_dropped_label,
            type(data).__name__,
        )
        return []

    valid = []
    dropped = 0
    for item in data:
        if not isinstance(item, dict):
            dropped += 1
            continue

        question = item.get("question")
        options = item.get("options")
        raw_idx = item["answer_index"] if "answer_index" in item else item.get("correct_index")

        if not isinstance(question, str) or not question.strip():
            dropped += 1
            continue
        if (
            not isinstance(options, list)
            or len(options) < 2
            or not all(isinstance(opt, str) and opt.strip() for opt in options)
        ):
            dropped += 1
            continue

        if isinstance(raw_idx, bool):
            dropped += 1
            continue
        if isinstance(raw_idx, int):
            idx = raw_idx
        elif isinstance(raw_idx, str) and re.fullmatch(r"\d+", raw_idx.strip()):
            idx = int(raw_idx.strip())
        else:
            dropped += 1
            continue

        if not (0 <= idx < len(options)):
            dropped += 1
            continue

        normalized = dict(item)
        normalized["answer_index"] = idx
        normalized["correct_index"] = idx
        valid.append(normalized)

    if dropped:
        current_app.logger.warning(
            "Dropped %d invalid Gemini %s item(s); keeping %d",
            dropped,
            total_dropped_label,
            len(valid),
        )
    return valid


def _validate_flashcard_items(data):
    if not isinstance(data, list):
        current_app.logger.warning(
            "Expected list from Gemini flashcards JSON, got %s",
            type(data).__name__,
        )
        return []

    valid = []
    dropped = 0
    for item in data:
        if not isinstance(item, dict):
            dropped += 1
            continue
        question = item.get("question")
        answer = item.get("answer")
        if (
            not isinstance(question, str) or not question.strip()
            or not isinstance(answer, str) or not answer.strip()
        ):
            dropped += 1
            continue
        valid.append(item)

    if dropped:
        current_app.logger.warning(
            "Dropped %d invalid Gemini flashcards item(s); keeping %d",
            dropped,
            len(valid),
        )
    return valid


def generate_quiz_content(topic_text, total_questions=10, rag_context=None):
    rag_block = _format_rag_block(rag_context)
    prompt = f"{rag_block}Generate a comprehensive quiz based on this content: '{topic_text[:4000]}'.\n"
    prompt += f"The quiz should have exactly {total_questions} multiple-choice questions.\n"
    prompt += "Return ONLY a JSON array of objects. Each object must have: 'question', 'options' (array of 4 strings), and 'answer_index' (0-3).\n"
    prompt += "Do not include markdown backticks or any other text."

    text = _call_gemini(prompt, is_json=True)
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError) as e:
        current_app.logger.warning("Error parsing Gemini quiz JSON: %s | raw=%r", e, text[:200])
        return []
    return _validate_quiz_items(parsed)

def generate_flashcards(topic_text, rag_context=None):
    rag_block = _format_rag_block(rag_context)
    prompt = f"{rag_block}Create 15 informative flashcards (Q&A style) from this content: '{topic_text[:4000]}'.\n"
    prompt += "Return ONLY a JSON array of objects with 'question' and 'answer' fields. No markdown."
    
    text = _call_gemini(prompt, is_json=True)
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError) as e:
        current_app.logger.warning("Error parsing Gemini flashcards JSON: %s | raw=%r", e, text[:200])
        return []
    return _validate_flashcard_items(parsed)

def generate_explanation(topic, rag_context=None):
    rag_block = _format_rag_block(rag_context)
    prompt = (
        f"{rag_block}Explain the topic '{topic}' in a warm, natural, teacher-like voice.\n"
        "Open directly with the core idea.\n"
        "Write in plain English using short sentences, short paragraphs, and smooth transitions.\n"
        "Separate paragraphs with a blank line.\n"
        "Use simple analogies where they help, and include one concrete example.\n"
        "Do not use markdown, bullets, headings, tables, asterisks, hashtags, or code formatting.\n"
        "Avoid sounding robotic or textbook-heavy.\n"
        "Make it feel like a person is calmly explaining the idea out loud.\n"
        "Keep it to about 250-300 words."
    )
    return _call_gemini(prompt)

def generate_summary(text, rag_context=None):
    rag_block = _format_rag_block(rag_context)
    prompt = (
        f"{rag_block}Summarize the following text in concise, natural plain English: '{text[:5000]}'\n"
        "Do not use markdown, bullets, headings, tables, asterisks, hashtags, or code formatting.\n"
        "Write short readable paragraphs only.\n"
        "Avoid special formatting symbols."
    )
    return _call_gemini(prompt)


def clean_generated_text(text):
    cleaned = str(text or '')
    cleaned = re.sub(r'```[\s\S]*?```', ' ', cleaned)
    cleaned = re.sub(r'`([^`]+)`', r'\1', cleaned)
    cleaned = re.sub(r'^\s*#{1,6}\s*', '', cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r'^\s*[-*+]\s+', '', cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r'^\s*\d+\.\s+', '', cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r'\*\*([^*]+)\*\*', r'\1', cleaned)
    cleaned = re.sub(r'\*([^*]+)\*', r'\1', cleaned)
    cleaned = re.sub(r'_([^_]+)_', r'\1', cleaned)
    cleaned = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1', cleaned)
    cleaned = cleaned.replace('|', ' ')
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    return cleaned.strip()
