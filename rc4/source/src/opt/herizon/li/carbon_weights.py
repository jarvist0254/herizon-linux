"""Offline CPU loader and request-local pooling for Carbon exports."""
from contextlib import contextmanager
from contextvars import ContextVar

_cache = ContextVar("herizon_features", default=None)


@contextmanager
def request_cache():
    values = {}
    token = _cache.set(values)
    try:
        yield
    finally:
        values.clear()
        _cache.reset(token)


def features(predictor, text, context, length):
    import torch
    cache = _cache.get()
    key = (id(predictor), text, context, length)
    if cache is not None and key in cache:
        return cache[key]
    sequence = predictor.tokenizer(text, context, truncation=False)['input_ids']
    if sequence and isinstance(sequence[0], list):
        sequence = sequence[0]
    inputs = predictor.tokenizer(text, context, truncation=True,
                                 max_length=length, return_tensors='pt')
    with torch.inference_mode():
        result = (predictor.model(inputs), len(sequence) > length)
    if cache is not None and len(cache) < 2:
        cache[key] = result
    return result


def load_packed(model, folder):
    import torch
    from safetensors import safe_open
    path = str(folder / 'model.safetensors')
    with safe_open(path, framework='pt', device='cpu') as packed:
        payload = set(packed.keys())
    def take(key):
        payload.remove(key)
        with safe_open(path, framework='pt', device='cpu') as packed:
            return packed.get_tensor(key)
    state = model.state_dict()
    with torch.no_grad():
        for name, dst in state.items():
            if name == 'lm_head.weight' and model.config.tie_word_embeddings:
                if dst.data_ptr() != state['model.embed_tokens.weight'].data_ptr():
                    raise ValueError('untied output embedding')
                continue
            scale = None
            if name + '.int8' in payload:
                src = take(name + '.int8')
                scale = take(name + '.scale')
                if (src.dtype != torch.int8 or src.ndim != 2 or
                        not scale.is_floating_point() or scale.shape != src.shape[:1]):
                    raise ValueError('invalid packed rows: ' + name)
            else:
                src = take(name)
                if not src.is_floating_point():
                    raise ValueError('invalid floating tensor: ' + name)
            if src.shape != dst.shape or dst.dtype != torch.float32:
                raise ValueError('incompatible tensor: ' + name)
            for offset in range(0, len(src), 1024):
                rows = slice(offset, offset + 1024)
                value = src[rows].float()
                if scale is not None:
                    value = value * scale[rows].float().unsqueeze(1)
                if not torch.isfinite(value).all():
                    raise ValueError('nonfinite tensor: ' + name)
                dst[rows].copy_(value)
            del src, scale, value
    if payload:
        raise ValueError('unexpected packed tensor')

