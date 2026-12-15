"""Advisory trained assistance composed with current reads and typed plans."""
import re
from pathlib import Path

from li.model_assets import ModelAssets, registry_path


class OSAssistant:
    def __init__(self, runtime, registry=None):
        self.runtime = runtime
        self.registry = registry_path(registry)
        self.assets = None
        self._semantic = self._grounded = None
        self.problem = None
        try:
            self.assets = ModelAssets.load(self.registry)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.problem = type(exc).__name__

    def status(self):
        return dict(state='AVAILABLE' if self.assets else 'UNAVAILABLE',
                    registry=str(self.registry), device='cpu', network_required=False,
                    trained_outputs_available=13 if self.assets else 0,
                    distinct_parameter_sets=2 if self.assets else 0,
                    trained_models_loaded=int(self._semantic is not None)+int(self._grounded is not None),
                    verified_components=sorted(self.assets.verified) if self.assets else [],
                    qualification='development_only', score_calibration='uncalibrated',
                    qualification_note=(self.assets.data.get('qualification_note') if self.assets else None),
                    problem=self.problem, advisory_only=True)

    def semantic(self):
        if self._semantic is None:
            if self.assets is None:
                raise ValueError('installed model registry unavailable')
            from li.model_inference import SemanticPredictor
            self._semantic = SemanticPredictor(self.assets)
        return self._semantic

    def grounded(self):
        if self._grounded is None:
            if self.assets is None:
                raise ValueError('installed model registry unavailable')
            from li.model_inference import GroundedPredictor
            self._grounded = GroundedPredictor(self.assets)
        return self._grounded

    def analyze(self, query, context='', heads=None):
        try:
            predictor = self.semantic()
            selected = heads or predictor.names
            paired = [head for head in selected if head != 'document_kind']
            predictions = predictor.many(paired, query, context) if paired else {}
            if 'document_kind' in selected:
                predictions.update(predictor.many(['document_kind'], context or query))
            for value in predictions.values():
                value['decision'] = ('CANDIDATE' if value['score'] >= .8 and not value.get('input_truncated', True) else 'ABSTAIN')
            return dict(state='ADVISORY', predictions=predictions,
                        advisory_only=True, authority_granted=False, route_admitted=False,
                        qualification='development_only', score_calibration='uncalibrated')
        except (OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
            self.problem = type(exc).__name__
            return dict(state='DEGRADED', reason=type(exc).__name__, predictions={},
                        advisory_only=True, authority_granted=False, route_admitted=False)

    def intent(self, query):
        # The original operator query alone reaches the typed planner.
        prepared = self.runtime.prepare(query)
        return prepared, self.analyze(query, heads=['intent', 'plan_family'])

    def retrieve(self, query, answer=False):
        from li.assisted_heads import verify_citations
        from li.rag.index import tokenize
        result = self.runtime.retrieve(query)
        roots = (*self.runtime.roots, self.runtime.system_root)
        citations = verify_citations(result['citations'], roots)
        result.update(citations=citations, answer=None, answer_state='NOT_REQUESTED' if not answer else 'ABSTAINED',
                      answer_mode='cited_model_candidate' if answer else 'source_excerpts', advisory_only=True)
        route = self.analyze(query, heads=['query_route'])
        result['query_advice'] = route
        result['model_state'] = route['state']
        if route['state'] != 'ADVISORY':
            return result
        # Score narrow source line windows, without allowing a truncated head
        # input to approve an answer. Long original citations remain visible.
        terms = set(tokenize(query))
        windows = []
        for citation in citations:
            for offset, line in enumerate(citation['text'].splitlines()):
                overlap = len(terms.intersection(tokenize(line)))
                if line.strip() and overlap:
                    window = dict(citation, text=line, start=citation['start']+offset, end=citation['start']+offset)
                    windows.append((overlap, citation.get('score', 0), window))
        windows.sort(key=lambda item: (item[0], item[1]), reverse=True)
        scored = []
        for overlap, _, citation in windows[:12]:
            advice = self.analyze(query, citation['text'], ['relevance', 'answerability', 'document_kind'])
            citation['head_advice'] = advice
            prediction = advice['predictions']
            relevant, supported = prediction.get('relevance', {}), prediction.get('answerability', {})
            eligible = (relevant.get('label') == 'relevant' and supported.get('label') == 'supported'
                        and min(relevant.get('score', 0), supported.get('score', 0)) >= .8
                        and not relevant.get('input_truncated', True) and not supported.get('input_truncated', True))
            if eligible:
                scored.append((overlap, relevant['score'], citation))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        result['evidence_advice'] = [item[2] for item in scored[:6]]
        if not answer or not scored:
            return result
        chosen = scored[0][2]
        try:
            candidate = self.grounded().answer(query, chosen['text'])
            # Exact contiguous words, case-insensitive; no paraphrase or latent
            # knowledge is released as evidence. The source is checked again.
            pattern = r'(?<!\w)' + re.escape(candidate.strip()) + r'(?!\w)'
            match = re.search(pattern, chosen['text'], re.I) if candidate.strip() else None
            current = verify_citations([chosen], roots)
            result['citations'] = verify_citations(citations, roots)
            if current and match:
                result.update(answer=chosen['text'][match.start():match.end()], answer_state='GROUNDED_CANDIDATE',
                              answer_citation=current[0], message='Model answer candidate matched current cited text. Review the source for meaning.')
            else:
                result['answer_reason'] = 'Candidate absent from current supplied evidence.'
        except (OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
            result.update(answer_reason=type(exc).__name__, model_state='DEGRADED')
        return result

    def autofill(self, query, fields, use_qrag=False):
        from li.assisted_heads import preview
        try:
            result = preview(self.runtime, query, fields, self.semantic(), use_qrag)
            result['model_state'] = 'ADVISORY'
            return result
        except (OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
            return dict(state='PREVIEW', submitted=False, model_state='DEGRADED', reason=type(exc).__name__,
                        fields=[dict(field=field, value=None, reason='MODEL_UNAVAILABLE') for field in fields])
