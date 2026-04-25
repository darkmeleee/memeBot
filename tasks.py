import io
import json
import logging
from datetime import datetime, timezone
from typing import Optional, List

from celery_app import celery_app
from config import Config
from database import Database, Meme
from s3_storage import S3Storage

logger = logging.getLogger(__name__)


def _safe_imports():
    Image = None
    numpy = None

    try:
        from PIL import Image as _Image

        Image = _Image
    except Exception:
        pass

    try:
        import numpy as _numpy

        numpy = _numpy
    except Exception:
        pass

    return Image, numpy


def _generate_image_description(image_bytes: bytes) -> str:
    import base64
    import requests
    from config import Config
    
    if not Config.OPENROUTER_API_KEY:
        logger.warning("OpenRouter API key not configured for image description")
        return ""
    
    try:
        Image, _ = _safe_imports()
        if Image is None:
            raise RuntimeError("Pillow not installed")
            
        img = Image.open(io.BytesIO(image_bytes))
        
        max_size = (1024, 1024)
        if img.size[0] > max_size[0] or img.size[1] > max_size[1]:
            img.thumbnail(max_size)
        
        buffer = io.BytesIO()
        img.save(buffer, format='JPEG', quality=85)
        img_base64 = base64.b64encode(buffer.getvalue()).decode('utf-8')
        
        headers = {
            "Authorization": f"Bearer {Config.OPENROUTER_API_KEY}",
            "Content-Type": "application/json"
        }
        
        prompt = """Describe this meme image in detail. Focus on:
1. Main characters or objects
2. Text visible in the image
3. Setting/background
4. Emotions or mood
5. Any cultural references or context

Keep it concise but descriptive (1-2 sentences)."""
        
        vision_models = [
            "google/gemini-pro-vision",
            "anthropic/claude-3-haiku",
            "openai/gpt-4-vision-preview"
        ]
        
        for model in vision_models:
            data = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": prompt
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{img_base64}"
                                }
                            }
                        ]
                    }
                ]
            }
            
            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=data,
                timeout=15
            )
            
            if response.status_code == 200:
                result = response.json()
                description = result["choices"][0]["message"]["content"].strip()
                logger.info(f"Generated image description with {model}: {description[:100]}...")
                return description
            else:
                logger.warning(f"Vision API error with {model}: {response.status_code}")
                continue
        
        logger.warning("All vision models failed for image description")
            
    except Exception as e:
        logger.error(f"Failed to generate image description: {e}")
    
    return ""


def _clip_embed_text(text: str):
    _, np = _safe_imports()
    if np is None:
        raise RuntimeError("NumPy not installed")

    try:
        import torch
        import open_clip
    except Exception as e:
        raise RuntimeError("CLIP dependencies not installed (torch, open_clip)") from e

    model, _, preprocess = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
    tokenizer = open_clip.get_tokenizer("ViT-B-32")

    model.eval()

    with torch.no_grad():
        tokens = tokenizer([text])
        text_features = model.encode_text(tokens)
        text_features = text_features / text_features.norm(dim=-1, keepdim=True)

    vec = text_features[0].cpu().numpy().astype(float).tolist()
    return vec


def _clip_embed_image(image_bytes: bytes):
    Image, np = _safe_imports()
    if np is None:
        raise RuntimeError("NumPy not installed")

    if Image is None:
        raise RuntimeError("Pillow not installed")

    try:
        import torch
        import open_clip
    except Exception as e:
        raise RuntimeError("CLIP dependencies not installed (torch, open_clip)") from e

    model, _, preprocess = open_clip.create_model_and_transforms("ViT-B-32", pretrained="laion2b_s34b_b79k")
    model.eval()

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    image_tensor = preprocess(img).unsqueeze(0)

    with torch.no_grad():
        image_features = model.encode_image(image_tensor)
        image_features = image_features / image_features.norm(dim=-1, keepdim=True)

    vec = image_features[0].cpu().numpy().astype(float).tolist()
    return vec


@celery_app.task(name="tasks.clip_embed_text")
def clip_embed_text_task(text: str) -> Optional[List[float]]:
    try:
        return _clip_embed_text(text)
    except Exception as e:
        logger.error(f"CLIP text embedding task failed: {e}")
        return None


@celery_app.task(name="tasks.cosine_similarity")
def cosine_similarity_task(a: List[float], b: List[float]) -> float:
    try:
        import numpy as np
        
        if not a or not b or len(a) != len(b):
            return 0.0

        a_vec = np.array(a, dtype=np.float32)
        b_vec = np.array(b, dtype=np.float32)
        
        norm_a = np.linalg.norm(a_vec)
        norm_b = np.linalg.norm(b_vec)
        
        if norm_a == 0 or norm_b == 0:
            return 0.0
            
        a_vec = a_vec / norm_a
        b_vec = b_vec / norm_b
        
        return float(np.dot(a_vec, b_vec))
    except Exception as e:
        logger.error(f"Cosine similarity task failed: {e}")
        return 0.0


@celery_app.task(name="tasks.llm_rank_candidates")
def llm_rank_candidates_task(query: str, candidates_data: List[dict]) -> List[dict]:
    try:
        import requests
        from config import Config
        
        if not Config.OPENROUTER_API_KEY or not candidates_data:
            return candidates_data

        headers = {
            "Authorization": f"Bearer {Config.OPENROUTER_API_KEY}",
            "Content-Type": "application/json"
        }
        
        candidates_text = "\n".join([
            f"{i+1}. Description: {data['description'] or 'No description'} | Tags: {data['tags']} | Caption: {data['caption'] or 'No caption'}"
            for i, data in enumerate(candidates_data)
        ])
        
        prompt = f"""You are a meme search expert. Given a user query and the top candidates from vector similarity search, rank them by actual relevance to the query.

Query: "{query}"

Candidates:
{candidates_text}

Return ONLY a JSON array of numbers (0.0 to 1.0) representing final relevance scores for each candidate in order. Consider semantic meaning, context, and user intent. Format: [0.9, 0.7, 0.8, ...]"""

        models_to_try = [
            Config.OPENROUTER_MODEL,
            "google/gemini-flash-1.5",
            "anthropic/claude-3-haiku",
            "openai/gpt-4o-mini"
        ]
        
        for model in models_to_try:
            data = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}]
            }
            
            response = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=data,
                timeout=10
            )
            
            if response.status_code == 200:
                result = response.json()
                content = result["choices"][0]["message"]["content"].strip()
                
                import json
                import re
                
                # Try to extract JSON array from response
                json_match = re.search(r'\[.*?\]', content, re.DOTALL)
                if json_match:
                    json_str = json_match.group(0)
                else:
                    json_str = content
                
                try:
                    scores = json.loads(json_str)
                    
                    if len(scores) == len(candidates_data):
                        logger.info(f"LLM ranking successful with model: {model}")
                        
                        ranked_candidates = []
                        for data, llm_score in zip(candidates_data, scores):
                            final_score = 0.7 * llm_score + 0.2 * data['vector_score'] + 0.1 * data['freshness_score']
                            data['final_score'] = min(final_score, 1.0)
                            ranked_candidates.append(data)
                        
                        ranked_candidates.sort(key=lambda x: x['final_score'], reverse=True)
                        return ranked_candidates
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse JSON from {model}: {e}")
                    logger.warning(f"Raw content: {content[:200]}...")
                    continue
            else:
                logger.warning(f"LLM ranking error with {model}: {response.status_code}")
                continue
        
        logger.warning("All LLM ranking models failed, returning original order")
        return candidates_data
        
    except Exception as e:
        logger.error(f"LLM ranking task failed: {e}")
        return candidates_data


@celery_app.task(name="tasks.process_meme")
def process_meme(meme_id: int) -> None:
    Config.validate()

    db = Database(Config.DATABASE_URL)
    s3 = S3Storage()

    session = db.get_session()
    try:
        meme = session.query(Meme).filter_by(id=meme_id).first()
        if not meme:
            return

        meme.processing_error = None

        if meme.file_type != "photo":
            meme.ocr_text = None
            meme.clip_embedding = None
            meme.processed_at = datetime.now(timezone.utc)
            session.commit()
            return

        file_bytes = s3.download_file_bytes(meme.s3_key)
        if not file_bytes:
            raise RuntimeError("Failed to download file from S3")

        image_description = ""
        try:
            image_description = _generate_image_description(file_bytes)
        except Exception as e:
            logger.warning(f"Image description failed for meme_id={meme_id}: {e}")

        clip_vec = None
        try:
            clip_vec = _clip_embed_image(file_bytes)
        except Exception as e:
            logger.warning(f"CLIP image embedding failed for meme_id={meme_id}: {e}")

        meme.ocr_text = None
        meme.image_description = image_description or None
        meme.clip_embedding = json.dumps(clip_vec) if clip_vec is not None else None
        meme.processed_at = datetime.now(timezone.utc)
        session.commit()

    except Exception as e:
        session.rollback()
        try:
            meme = session.query(Meme).filter_by(id=meme_id).first()
            if meme:
                meme.processing_error = str(e)
                session.commit()
        except Exception:
            session.rollback()
        logger.exception(f"process_meme failed meme_id={meme_id}: {e}")
    finally:
        session.close()
