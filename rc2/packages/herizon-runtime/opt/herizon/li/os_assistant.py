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
        self.failed_components = {}
        self.problem = None
        try:
            self.assets = ModelAssets.load(self.registry)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.problem = type(exc).__name__

    def status(self):
        state=('DEGRADED' if self.problem or self.failed_components else 'AVAILABLE') if self.assets else 'UNAVAILABLE'
        return dict(state=state,
                    registry=str(self.registry), device='cpu', network_required=False,
                    trained_outputs_available=13 if state == 'AVAILABLE' else 0,
                    distinct_parameter_sets=2 if self.assets else 0,
                    trained_models_loaded=int(self._semantic is not None)+int(self._grounded is not None),
                    verified_components=sorted(self.assets.verified) if self.assets else [],
                    qualification='development_only', score_calibration='uncalibrated',
                    qualification_note=(self.assets.data.get('qualification_note') if self.assets else None),
                    problem=self.problem or next(iter(self.failed_components.values()), None),
                    failed_components=sorted(self.failed_components), advisory_only=True)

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
            if any(head not in predictor.names for head in selected):
                return dict(state='DEGRADED', reason_code='UNKNOWN_HEAD',
                            reason='Choose a trained head from available_heads.',
                            available_heads=list(predictor.names), predictions={},
                            advisory_only=True, authority_granted=False, route_admitted=False)
            paired = [head for head in selected if head != 'document_kind']
            predictions = predictor.many(paired, query, context) if paired else {}
            if 'document_kind' in selected:
                predictions.update(predictor.many(['document_kind'], context or query))
            for value in predictions.values():
                value['decision'] = ('CANDIDATE' if value['score'] >= .8 and not value.get('input_truncated', True) else 'ABSTAIN')
            self.problem=None
            self.failed_components.pop('semantic', None)
            return dict(state='ADVISORY', predictions=predictions,
                        advisory_only=True, authority_granted=False, route_admitted=False,
                        qualification='development_only', score_calibration='uncalibrated')
        except Exception as exc:
            self.problem = type(exc).__name__
            self.failed_components['semantic'] = type(exc).__name__
            return dict(state='DEGRADED', reason=type(exc).__name__, predictions={},
                        advisory_only=True, authority_granted=False, route_admitted=False)

    def observe(self, query, observed, *, route_head=None):
        from li.os_observed_models import (HEADS, validate_observation, evidence_for,
                                           merge_observed_result, evidence_supported)
        validate_observation(observed)
        citation = evidence_for(query, observed)
        context = citation['text'] if citation else ''
        analyzed = self.analyze(query, context, heads=list(HEADS))
        digest = observed['snapshot_sha256']
        heads = {name: {**value, 'snapshot_sha256': digest}
                 for name, value in analyzed.get('predictions', {}).items()}
        try:
            route = route_head.predict(query) if route_head is not None else {}
        except Exception:
            route = {}
        route = {**route, 'snapshot_sha256': digest}
        grounded = dict(state='ABSTAINED', snapshot_sha256=digest)
        blocked = any(heads.get(name, {}).get('decision') == 'CANDIDATE'
                      and heads[name].get('label') == label
                      for name, label in [('intent', 'unknown'), ('plan_family', 'refuse'),
                                          ('answerability', 'unsupported')])
        if (citation and analyzed.get('state') == 'ADVISORY' and not blocked and evidence_supported(heads)
                and route.get('label') in {'system', 'diagnose'}
                and route.get('decision') == 'CANDIDATE'):
            try:
                answer = self.grounded().answer(query, context)
                grounded.update(state='GROUNDED_CANDIDATE', answer=answer, citation=citation)
            except Exception as exc:
                grounded.update(state='DEGRADED', reason=type(exc).__name__)
        identities = {name: self.assets.data['components'][name]['files']['model.safetensors']
                      for name in ('semantic', 'grounded')} if self.assets else {}
        identities['route'] = getattr(route_head, 'weight_sha256', None)
        candidate = {'actions': [], 'model_advisory': dict(semantic_heads=heads, route=route,
                     grounded=grounded, model_identities=identities,
                     loaded_components=dict(semantic=getattr(self, '_semantic', None) is not None,
                                            grounded=getattr(self, '_grounded', None) is not None,
                                            route=route_head is not None),
                     qualification='development_only', authority_granted=False)}
        baseline = {**observed['baseline'], 'actions': [], 'citations': observed['citations']}
        return merge_observed_result(baseline, observed, candidate)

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
        def finish():
            result['citations'] = verify_citations(result['citations'], roots)
            result['evidence_advice'] = verify_citations(result.get('evidence_advice', []), roots)
            if result.get('answer_citation') and not verify_citations([result['answer_citation']], roots):
                result.update(answer=None, answer_state='ABSTAINED', answer_citation=None)
            if not result['citations']:
                result['state'] = 'INSUFFICIENT_EVIDENCE'
            return result
        route = self.analyze(query, heads=['query_route'])
        result['query_advice'] = route
        result['model_state'] = route['state']
        if route['state'] != 'ADVISORY':
            return finish()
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
            return finish()
        chosen = scored[0][2]
        try:
            candidate = self.grounded().answer(query, chosen['text'])
            self.failed_components.pop('grounded', None)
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
        except Exception as exc:
            self.failed_components['grounded'] = type(exc).__name__
            result.update(answer_reason=type(exc).__name__, model_state='DEGRADED')
        return finish()

    def autofill(self, query, fields, use_qrag=False):
        from li.assisted_heads import preview
        try:
            result = preview(self.runtime, query, fields, self.semantic(), use_qrag)
            result['model_state'] = 'ADVISORY'
            return result
        except Exception as exc:
            return dict(state='PREVIEW', submitted=False, model_state='DEGRADED', reason=type(exc).__name__,
                        fields=[dict(field=field, value=None, reason='MODEL_UNAVAILABLE') for field in fields])
