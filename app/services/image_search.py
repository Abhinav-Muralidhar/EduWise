import io
import requests
import tempfile
import os
import urllib.parse
from flask import current_app
from PIL import Image

_PPTX_SUPPORTED_FORMATS = {
    'BMP': '.bmp',
    'GIF': '.gif',
    'JPEG': '.jpg',
    'PNG': '.png',
    'TIFF': '.tiff',
    'WMF': '.wmf',
}

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000

def get_image_urls_for_topic_google(query):
    """
    Searches Google Custom Search and returns a list of image URLs.
    """
    api_key = current_app.config['CUSTOM_SEARCH_API_KEY']
    cx_id = current_app.config['CUSTOM_SEARCH_CX_ID']
    
    if not api_key or not cx_id:
        current_app.logger.warning("Google Custom Search API Key or CX ID not set. Skipping image search.")
        return []
    
    excluded_sites = ["researchgate.net", "mdpi.com", "ieee.org", "sciencedirect.com"]
    excluded_sites_query = " ".join([f"-site:{site}" for site in excluded_sites])
    search_query = f"{query} {excluded_sites_query}"
    
    try:
        url = "https://www.googleapis.com/customsearch/v1"
        params = {
            'key': api_key,
            'cx': cx_id,
            'q': search_query,
            'searchType': 'image',
            'num': 3,
            'safe': 'high',
            'imgSize': 'large',
        }
        
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        image_urls = []
        if data.get('items') and len(data['items']) > 0:
            for item in data['items']:
                image_url = item.get('link', '')
                clean_path = urllib.parse.urlparse(image_url).path.lower()
                if clean_path.endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp')) or image_url.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp')):
                    image_urls.append(image_url)
            
            return image_urls
                
    except Exception as e:
        current_app.logger.exception("Error fetching image from Google Custom Search: %s", e)
    return []

def download_image_to_tempfile(image_url):
    """
    Downloads an image from a URL and saves it to a temporary file.
    """
    if not image_url:
        return None
    try:
        headers = {'User-Agent': 'Mozilla/5.0'}
        response = requests.get(image_url, headers=headers, timeout=10, stream=True)
        response.raise_for_status()
        
        content_type = response.headers.get('content-type')
        if not content_type or not content_type.startswith('image/'):
            current_app.logger.debug("Skipping download, non-image content type: %s from %s", content_type, image_url)
            return None

        chunks = []
        total_bytes = 0
        for chunk in response.iter_content(8192):
            if not chunk:
                continue
            total_bytes += len(chunk)
            if total_bytes > MAX_IMAGE_BYTES:
                current_app.logger.warning(
                    "Skipping image exceeding max bytes (%d > %d) from %s",
                    total_bytes, MAX_IMAGE_BYTES, image_url,
                )
                return None
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)

        img = Image.open(io.BytesIO(raw_bytes))
        width, height = img.size
        if width * height > MAX_IMAGE_PIXELS:
            current_app.logger.warning(
                "Skipping image exceeding max pixels (%dx%d > %d) from %s",
                width, height, MAX_IMAGE_PIXELS, image_url,
            )
            return None
        img.load()
        fmt = (img.format or '').upper()

        if fmt in _PPTX_SUPPORTED_FORMATS:
            suffix = _PPTX_SUPPORTED_FORMATS[fmt]
            data_to_write = raw_bytes
        else:
            if img.mode not in ('RGB', 'RGBA', 'L', 'P'):
                img = img.convert('RGBA')
            out_buf = io.BytesIO()
            img.save(out_buf, format='PNG')
            suffix = '.png'
            data_to_write = out_buf.getvalue()

        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        try:
            temp_file.write(data_to_write)
        finally:
            temp_file.close()
        return temp_file.name
    except Exception as e:
        current_app.logger.exception("Error downloading image: %s", e)
    return None
