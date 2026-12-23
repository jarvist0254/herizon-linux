"""CPU-only inference from local, verified safetensors; no training imports."""
import os
from li.adaptive import policy
from li.carbon_weights import features, load_packed
os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'

ABSTAIN = 'The supplied evidence does not answer this question.'


def grounded_prompt(tokenizer, query, context):
    if not isinstance(query, str) or not isinstance(context, str) or len(query) > 4096 or len(context) > 262144:
        raise ValueError('inference input bound exceeded')
    prefix = tokenizer.encode('Answer using only the evidence. If unsupported, say: ' + ABSTAIN + '\nEvidence:\n', add_special_tokens=False)
    suffix = tokenizer.encode('\nQuestion: ' + query + '\nAnswer:', add_special_tokens=False)
    evidence = tokenizer.encode(context, add_special_tokens=False)
    prompt = prefix + evidence + suffix
    if len(prompt) > 319:
        raise ValueError('grounded prompt exceeds trained budget; narrow evidence or question')
    return prompt


class SemanticPredictor:
    def __init__(self, assets):
        import json
        import torch
        from transformers import AutoConfig, AutoModel, AutoTokenizer
        from safetensors.torch import load_file
        folder = assets.verify('semantic')
        self.config = json.loads((folder / 'config.json').read_text())
        self.encoder_sha256 = assets.data['components']['semantic']['files']['model.safetensors']
        self.labels = self.config['labels']
        self.names = sorted(self.labels)
        self.tokenizer = AutoTokenizer.from_pretrained(folder / 'tokenizer', local_files_only=True, trust_remote_code=False)

        class Model(torch.nn.Module):
            def __init__(inner):
                super().__init__()
                config = AutoConfig.from_pretrained(folder / 'encoder_config', local_files_only=True, trust_remote_code=False)
                inner.encoder = AutoModel.from_config(config, trust_remote_code=False, attn_implementation='sdpa')
                inner.outputs = torch.nn.ModuleDict({name: torch.nn.Linear(config.hidden_size, len(values)) for name, values in self.labels.items()})

            def forward(inner, inputs):
                encoded = inner.encoder(**inputs).last_hidden_state
                mask = inputs['attention_mask'].unsqueeze(-1)
                return (encoded * mask).sum(1) / mask.sum(1).clamp(min=1)

        torch.set_num_threads(policy()['head_threads'])
        self.model = Model().eval()
        if assets.data['components']['semantic'].get('storage') == 'carbon-row-int8-v1':
            load_packed(self.model, folder)
        else:
            self.model.load_state_dict(load_file(str(folder / 'model.safetensors'), device='cpu'), strict=True)

    def many(self, heads, text, context=''):
        import torch
        if len(text) > 4096 or len(context) > 262144:
            raise ValueError('inference input bound exceeded')
        if any(name not in self.labels for name in heads):
            raise ValueError('unknown trained head')
        with torch.inference_mode():
            pooled, truncated = features(self, text, context, self.config['length'])
            result = {}
            for head in heads:
                probs = self.model.outputs[head](pooled)[0].softmax(-1)
                index = int(probs.argmax())
                result[head] = dict(label=self.labels[head][index], score=float(probs[index]),
                                    score_calibration='uncalibrated', advisory_only=True,
                                    input_truncated=truncated)
            return result

    def __call__(self, head, text, context=''):
        return self.many([head], text, context)[head]


class GroundedPredictor:
    def __init__(self, assets):
        import torch
        from transformers import AutoTokenizer, AutoModelForCausalLM
        folder = assets.verify('grounded')
        self.tokenizer = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
        if assets.data['components']['grounded'].get('storage') == 'carbon-row-int8-v1':
            from transformers import AutoConfig
            torch.set_num_threads(policy()['head_threads'])
            config = AutoConfig.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
            from transformers.modeling_utils import no_init_weights
            with no_init_weights():
                self.model = AutoModelForCausalLM.from_config(config, trust_remote_code=False,
                         torch_dtype=torch.float32, attn_implementation='sdpa').eval()
            self.model.tie_weights()
            load_packed(self.model, folder)
            return
        self.model = AutoModelForCausalLM.from_pretrained(folder, local_files_only=True, trust_remote_code=False,
                                                        use_safetensors=True, torch_dtype=torch.float32,
                                                        attn_implementation='sdpa').eval()
        torch.set_num_threads(policy()['head_threads'])

    def answer(self, query, context):
        import torch
        prompt = grounded_prompt(self.tokenizer, query, context)
        inputs = torch.tensor([prompt], dtype=torch.long)
        with torch.inference_mode():
            output = self.model.generate(inputs, attention_mask=torch.ones_like(inputs), max_new_tokens=64,
                                         do_sample=False, pad_token_id=self.tokenizer.eos_token_id)
        return self.tokenizer.decode(output[0, len(prompt):], skip_special_tokens=True).strip()
