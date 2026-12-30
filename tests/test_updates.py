"""Exercise source failures and history transitions without model/API calls."""
import base64
from datetime import datetime, timedelta, timezone
from email.message import Message
import gzip
import hashlib
from http.client import IncompleteRead
import json
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.response import addinfourl

from stealthprint.updates import SOURCES, candidate_ids, group_updates, load_state, refresh_monitor


NOW = datetime(2026, 10, 20, tzinfo=timezone.utc)
ROUTER = next(s for s in SOURCES if s['id'] == 'openrouter')
FEED = SOURCES[0]
HF = next(s for s in SOURCES if s['kind'] == 'huggingface')
SDK = next(s for s in SOURCES if s['id'] == 'openai-sdk')


def response(payload, headers=None):
    return 200, headers or {}, json.dumps(payload).encode()


def catalog(*names):
    return {'data': [{'id': name, 'name': name, 'context_length': 128000} for name in names],
            'total_count': len(names), 'links': {'next': None}}


def feed(identity, text='a report', kind='leak'):
    return {'items': [{'id': identity, 'title': 'Example model', 'url': 'https://example.com/model',
                      'date_published': '2026-10-17T01:00:00Z', 'content_text': text, 'tags': [kind]}]}


def hf_model(name):
    return {'id': name, 'sha': 'revision1', 'siblings': [{'rfilename': 'config.json'}]}


class PaginationLinkTests(unittest.TestCase):
    def test_next_relation_variants_preserve_page_two(self):
        from stealthprint import updates

        target = '?author=deepseek-ai&cursor=two,2'
        revised = {**hf_model('org/b'), 'sha': 'r2'}
        before = updates._normalize(HF, [hf_model('org/a'), hf_model('org/b')])
        for attributes in ('rel=next', 'title="page, two; part B"; REL = "prev NEXT"'):
            with self.subTest(attributes=attributes):
                links = f'<?first>; rel=first; title="continue, later", <{target}>; {attributes}'
                first = response([hf_model('org/a')], {'link': links})
                with patch.object(updates, '_fetch', side_effect=[first, response([revised])]) as fetch:
                    after, _, evidence = updates._collect(HF, {}, 0)
                events = updates._events(HF, before, after, NOW.isoformat(), 'old', 'new', [])
                self.assertEqual([(e['entity_id'], e['kind']) for e in events], [('org/b', 'changed')])
                self.assertEqual([c.args[0] for c in fetch.call_args_list], [HF['url'], HF['url'].split('?')[0] + target])
                self.assertEqual(len(evidence['responses']), 2)

    def test_quoted_title_is_not_a_next_relation(self):
        from stealthprint import updates

        page = response([hf_model('org/a')], {'link': '<?first>; title="label; rel=next"; rel=first'})
        with patch.object(updates, '_fetch', side_effect=[page]) as fetch:
            after, _, _ = updates._collect(HF, {}, 0)
        self.assertEqual(list(after), ['org/a'])
        self.assertEqual(fetch.call_count, 1)


class AmbiguousCatalogTests(unittest.TestCase):
    def test_duplicate_members_cannot_create_false_catalog_changes(self):
        from stealthprint import updates

        model_dev = next(s for s in SOURCES if s['kind'] == 'models-dev')
        cases = [
            (ROUTER, b'{"data":[{"id":"keep","name":"keep"},{"id":"old","name":"old"}],'
                     b'"total_count":2,"data":[{"id":"keep","name":"keep"}],"total_count":1}'),
            (ROUTER, b'{"data":[{"id":"old","id":"new","name":"new"}],"total_count":1}'),
            (model_dev, b'{"opencode":{"models":{"same":{"name":"old"},"same":{"name":"new"}}}}'),
            (FEED, b'{"items":[{"id":"story","title":"Story","url":"https://example.com/story",'
                   b'"date_published":"2026-10-17T01:00:00Z","content_text":"report",'
                   b'"tags":["leak"],"tags":["release"]}]}'),
        ]
        for source, body in cases:
            with self.subTest(source=source['id'], body=body), \
                    patch.object(updates, '_fetch', return_value=(200, {}, body)):
                with self.assertRaisesRegex(ValueError, 'duplicate object member'):
                    updates._collect(source, {}, 0)

    def test_duplicate_member_on_later_page_fails_the_whole_collection(self):
        from stealthprint import updates

        page_one = response([hf_model('org/a')], {'link': '<?cursor=two>; rel=next'})
        page_two = (200, {}, b'[{"id":"org/b","sha":"old","sha":"new","siblings":[]}]')
        with patch.object(updates, '_fetch', side_effect=[page_one, page_two]) as fetch:
            with self.assertRaisesRegex(ValueError, 'duplicate object member'):
                updates._collect(HF, {}, 0)
            self.assertEqual(fetch.call_count, 2)

    def test_unique_member_catalog_and_repeated_keys_in_distinct_objects_still_work(self):
        from stealthprint import updates

        body = response(catalog('keep', 'old'))
        with patch.object(updates, '_fetch', return_value=body):
            inventory, _, evidence = updates._collect(ROUTER, {}, 0)
        self.assertEqual(list(inventory), ['keep', 'old'])
        self.assertEqual(evidence['responses'][0]['body'], body[2].decode())


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def run_refresh(self, *replies, sources=(ROUTER,), minutes=0):
        with patch('stealthprint.updates._fetch', side_effect=replies) as fetch:
            state = refresh_monitor(self.directory, sources=sources, now=NOW + timedelta(minutes=minutes))
        return state, fetch

    def test_directory_baseline_reorder_repeat_and_conditional_fetch(self):
        state, _ = self.run_refresh(response(catalog('a', 'b'), {'etag': 'v1'}))
        self.assertEqual(state['events'], [])
        evidence = state['sources']['openrouter']['evidence']
        state, _ = self.run_refresh(response(catalog('b', 'a'), {'etag': 'v2'}), minutes=5)
        self.assertEqual(state['events'], [])
        self.assertEqual(state['sources']['openrouter']['evidence'], evidence)
        state, fetch = self.run_refresh((304, {}, b''), minutes=10)
        self.assertEqual(fetch.call_args.args[1], {'If-None-Match': 'v2'})
        self.assertEqual(state['sources']['openrouter']['last_success_at'], (NOW + timedelta(minutes=10)).isoformat())
        self.assertIsNone(state['sources']['openrouter']['error'])
        self.assertEqual(len(list(self.directory.glob('evidence/*'))), 1)

    def test_missing_and_restored_have_immutable_before_and_after_evidence(self):
        self.run_refresh(response(catalog('a', 'b')))
        removed, _ = self.run_refresh(response(catalog('a')), minutes=5)
        event = removed['events'][0]
        self.assertEqual((event['entity_id'], event['kind']), ('b', 'missing'))
        self.assertIsNone(event['after'])
        self.assertIn('b', gzip.decompress((self.directory / event['before_evidence']).read_bytes()).decode())
        restored, _ = self.run_refresh(response(catalog('a', 'b')), minutes=10)
        self.assertEqual([e['kind'] for e in restored['events']], ['missing', 'restored'])
        self.assertNotEqual(restored['events'][0]['id'], restored['events'][1]['id'])

    def test_feed_rolloff_does_not_retract_and_revision_preserves_actual_old_evidence(self):
        first, _ = self.run_refresh(response(feed('old', 'original')), sources=(FEED,))
        original_evidence = first['events'][0]['evidence']
        self.run_refresh(response(feed('other')), sources=(FEED,), minutes=5)
        revised, _ = self.run_refresh(response(feed('old', 'corrected', 'release')), sources=(FEED,), minutes=10)
        self.assertEqual([e['kind'] for e in revised['events']], ['reported', 'reported', 'changed'])
        event = revised['events'][-1]
        self.assertEqual(event['before']['summary'], 'original')
        self.assertEqual(event['after']['summary'], 'corrected')
        self.assertEqual(event['before_evidence'], original_evidence)
        self.assertEqual(event['published_at'], '2026-10-17T01:00:00Z')
        self.assertEqual(len(revised['sources'][FEED['id']]['inventory']), 2)
        repeated, _ = self.run_refresh(response(feed('old', 'corrected', 'release')), sources=(FEED,), minutes=15)
        self.assertEqual(repeated['events'], revised['events'])

    def test_feed_accepts_missing_tags_without_masking_other_stories(self):
        untagged = feed('ordinary')['items'][0]
        del untagged['tags']
        tagged = feed('release', kind='release')['items'][0]
        state, _ = self.run_refresh(response({'items': [untagged, tagged]}), sources=(FEED,))
        saved = state['sources'][FEED['id']]
        self.assertIsNone(saved['error'])
        self.assertEqual(saved['inventory']['ordinary']['tags'], [])
        self.assertEqual(saved['inventory']['release']['tags'], ['release'])
        self.assertEqual([(e['entity_id'], e['kind']) for e in state['events']],
                         [('ordinary', 'reported'), ('release', 'reported')])
        evidence = gzip.decompress((self.directory / saved['evidence']).read_bytes())
        raw = json.loads(json.loads(evidence)['responses'][0]['body'])
        self.assertNotIn('tags', raw['items'][0])

        repeated, _ = self.run_refresh(response({'items': [{**untagged, 'tags': []}, tagged]}),
                                       sources=(FEED,), minutes=5)
        self.assertEqual(repeated['events'], state['events'])
        self.assertEqual(repeated['sources'][FEED['id']]['evidence'], saved['evidence'])

    def test_feed_rejects_invalid_explicit_tags_without_replacing_history(self):
        initial, _ = self.run_refresh(response(feed('known')), sources=(FEED,))
        before = initial['sources'][FEED['id']]
        for index, tags in enumerate((None, 'release', ['release', 2]), start=1):
            with self.subTest(tags=tags):
                malformed = feed('bad')
                malformed['items'][0]['tags'] = tags
                state, _ = self.run_refresh(response(malformed), sources=(FEED,), minutes=index * 5)
                after = state['sources'][FEED['id']]
                self.assertIsNotNone(after['error'])
                self.assertEqual(state['events'], initial['events'])
                for key in ('inventory', 'evidence', 'last_success_at'):
                    self.assertEqual(after[key], before[key])

    def test_one_source_failure_does_not_block_other_and_keeps_baseline(self):
        self.run_refresh(response(catalog('a')))
        state, _ = self.run_refresh(OSError('offline'), response(feed('news')), sources=(ROUTER, FEED), minutes=5)
        self.assertEqual(list(state['sources']['openrouter']['inventory']), ['a'])
        self.assertIn('offline', state['sources']['openrouter']['error'])
        self.assertEqual(state['sources']['openrouter']['last_success_at'], NOW.isoformat())
        self.assertEqual(state['events'][0]['source_id'], FEED['id'])
        state, _ = self.run_refresh(response(catalog('a')), sources=(ROUTER,), minutes=10)
        self.assertIsNone(state['sources']['openrouter']['error'])

    def test_truncated_http_body_does_not_stop_another_source(self):
        state, _ = self.run_refresh(IncompleteRead(b'partial', 10), response(feed('news')), sources=(ROUTER, FEED))
        self.assertIn('IncompleteRead', state['sources']['openrouter']['error'])
        self.assertIsNone(state['sources'][FEED['id']]['error'])
        self.assertEqual(len(state['events']), 1)

    def test_rate_limit_uses_retry_after_without_retrying_early(self):
        error = HTTPError(ROUTER['url'], 429, 'slow down', {'Retry-After': '3600'}, io.BytesIO())
        state, _ = self.run_refresh(error)
        self.assertEqual(state['sources']['openrouter']['next_check_at'], (NOW + timedelta(hours=1)).isoformat())
        state, fetch = self.run_refresh(minutes=30)
        fetch.assert_not_called()
        self.assertIn('429', state['sources']['openrouter']['error'])

    def test_retry_after_http_date_and_bad_value(self):
        for retry, expected in [('Tue, 20 Oct 2026 01:00:00 GMT', 60), ('garbage', 5)]:
            with self.subTest(retry=retry):
                error = HTTPError(ROUTER['url'], 503, 'busy', {'Retry-After': retry}, io.BytesIO())
                with patch('stealthprint.updates._fetch', side_effect=error):
                    state = refresh_monitor(self.directory / retry[:3], sources=(ROUTER,), now=NOW)
                self.assertEqual(state['sources']['openrouter']['next_check_at'], (NOW + timedelta(minutes=expected)).isoformat())

    def test_corrupt_or_incomplete_response_cannot_replace_baseline(self):
        self.run_refresh(response(catalog('a')))
        for payload in [{'data': [], 'total_count': 1},
                        {'data': [], 'links': {'next': 'https://example.com/next'}},
                        catalog('a', 'a'), {'data': None}]:
            with self.subTest(payload=payload):
                state, _ = self.run_refresh(response(payload), minutes=5)
                self.assertEqual(list(state['sources']['openrouter']['inventory']), ['a'])
                self.assertEqual(state['events'], [])
                self.assertIsNotNone(state['sources']['openrouter']['error'])
                # Make the following independent failure due at the same timestamp.
                state['sources']['openrouter']['next_check_at'] = NOW.isoformat()
                (self.directory / 'state.json').write_text(json.dumps(state))

    def test_nested_collection_fields_must_be_arrays(self):
        tracker = next(source for source in SOURCES if source['kind'] == 'tracker')
        pages = {'pages': [{'slug': 'a', 'model': 'A', 'path': '/a', 'stage': 'release'}]}
        for source, records, key in [(ROUTER, catalog('a'), 'data'), (tracker, pages, 'pages'),
                                     (FEED, feed('a'), 'items')]:
            for invalid in ({}, ''):
                with self.subTest(source=source['id'], invalid=invalid), tempfile.TemporaryDirectory() as tmp:
                    def refresh(payload, minutes):
                        with patch('stealthprint.updates._fetch', return_value=response(payload)):
                            return refresh_monitor(tmp, sources=(source,), now=NOW + timedelta(minutes=minutes))

                    baseline = refresh(records, 0)
                    before = baseline['sources'][source['id']]
                    broken = refresh({key: invalid}, 15)
                    saved = broken['sources'][source['id']]
                    self.assertIsNotNone(saved['error'])
                    for field in ('inventory', 'evidence', 'last_success_at'):
                        self.assertEqual(saved[field], before[field])
                    self.assertEqual(broken['events'], baseline['events'])
                    self.assertEqual(load_state(tmp), broken)

                    # An actual empty list is still valid. Catalogs lose their entry;
                    # a rolling feed retains its earlier story without retracting it.
                    recovered = refresh({key: []}, 30)
                    current = recovered['sources'][source['id']]
                    self.assertIsNone(current['error'])
                    self.assertEqual(current['last_success_at'], (NOW + timedelta(minutes=30)).isoformat())
                    if source == FEED:
                        self.assertEqual(current['inventory'], before['inventory'])
                        self.assertEqual(recovered['events'], baseline['events'])
                    else:
                        self.assertEqual(current['inventory'], {})
                        self.assertEqual([(e['entity_id'], e['kind']) for e in recovered['events']],
                                         [('a', 'missing')])

    def test_malformed_source_fields_are_isolated_at_the_parser_boundary(self):
        invalid_date = feed('bad-date')
        invalid_date['items'][0]['date_published'] = None
        invalid_url = feed('bad-url')
        invalid_url['items'][0]['url'] = 42
        models_dev = next(s for s in SOURCES if s['id'] == 'models-dev')
        cases = [(FEED, invalid_date), (FEED, invalid_url), (ROUTER, []),
                 (ROUTER, {'data': [], 'links': []}), (models_dev, {'opencode': {'models': None}})]
        for index, (source, payload) in enumerate(cases):
            with self.subTest(source=source['id'], payload=payload):
                other = ROUTER if source == FEED else FEED
                good = catalog('ok') if other == ROUTER else feed('ok')
                with patch('stealthprint.updates._fetch', side_effect=[response(payload), response(good)]):
                    state = refresh_monitor(self.directory / str(index), sources=(source, other), now=NOW)
                self.assertIsNotNone(state['sources'][source['id']]['error'])
                self.assertIsNone(state['sources'][other['id']]['error'])

    def test_unsolicited_304_cannot_mark_a_catalog_healthy(self):
        sources = (ROUTER, HF)
        # The router has no validator; HF deliberately re-reads every page even
        # when the first page of the previous collection supplied an ETag.
        baseline, _ = self.run_refresh(response(catalog('example')),
                                       response([hf_model('org/example')], {'etag': 'page-one'}),
                                       sources=sources)
        self.run_refresh(OSError('offline'), OSError('offline'), sources=sources, minutes=15)
        state, fetch = self.run_refresh((304, {}, b''), (304, {}, b''), sources=sources, minutes=30)
        self.assertEqual([call.args[1] for call in fetch.call_args_list], [{}, {}])
        for source in sources:
            with self.subTest(source=source['id']):
                old = baseline['sources'][source['id']]
                saved = state['sources'][source['id']]
                self.assertEqual(saved['last_success_at'], old['last_success_at'])
                self.assertIn('304', saved['error'])
                self.assertEqual(saved['inventory'], old['inventory'])
                self.assertEqual(saved['evidence'], old['evidence'])
        self.assertEqual(state['events'], baseline['events'])

    def test_last_modified_validation_can_confirm_a_stored_catalog(self):
        modified = 'Tue, 20 Oct 2026 00:00:00 GMT'
        self.run_refresh(response(catalog('example'), {'last-modified': modified}))
        state, fetch = self.run_refresh((304, {}, b''), minutes=5)
        self.assertEqual(fetch.call_args.args[1], {'If-Modified-Since': modified})
        saved = state['sources'][ROUTER['id']]
        self.assertIsNone(saved['error'])
        self.assertEqual(saved['last_success_at'], (NOW + timedelta(minutes=5)).isoformat())

    def test_304_without_baseline_is_not_success(self):
        state, _ = self.run_refresh((304, {}, b''))
        self.assertNotIn('last_success_at', state['sources']['openrouter'])
        self.assertIn('304', state['sources']['openrouter']['error'])

    def test_malformed_huggingface_file_list_keeps_the_last_good_inventory(self):
        model = hf_model('org/example')
        invalid_lists = [{}, '', [{'rfilename': 17}], [{'rfilename': None}],
                         [{'rfilename': ''}], ['config.json'], [{}]]
        for index, malformed in enumerate(invalid_lists):
            with self.subTest(siblings=malformed):
                directory = self.directory / str(index)

                def refresh(siblings, minutes):
                    with patch('stealthprint.updates._fetch', side_effect=[
                            response([{**model, 'siblings': siblings}]),
                            response(catalog('healthy'))]):
                        return refresh_monitor(directory, sources=(HF, ROUTER),
                                               now=NOW + timedelta(minutes=minutes))

                baseline = refresh(model['siblings'], 0)
                broken = refresh(malformed, 15)
                status = broken['sources'][HF['id']]
                self.assertIsNotNone(status['error'])
                for key in ('inventory', 'evidence', 'last_success_at'):
                    self.assertEqual(status[key], baseline['sources'][HF['id']][key])
                self.assertEqual(broken['events'], [])
                self.assertEqual(broken['sources'][ROUTER['id']]['last_success_at'],
                                 (NOW + timedelta(minutes=15)).isoformat())
                self.assertEqual(load_state(directory), broken)

                recovered = refresh(model['siblings'], 30)
                self.assertIsNone(recovered['sources'][HF['id']]['error'])
                self.assertEqual(recovered['events'], [])

                # A genuine empty array does clear the files, exactly once.
                emptied = refresh([], 45)
                self.assertIsNone(emptied['sources'][HF['id']]['error'])
                self.assertEqual(len(emptied['events']), 1)
                event = emptied['events'][0]
                self.assertEqual((event['kind'], event['before']['files'], event['after']['files']),
                                 ('changed', ['config.json'], []))

    def test_huggingface_follows_all_pages_and_never_partially_commits(self):
        next_url = HF['url'] + '&cursor=next'
        first = response([hf_model('deepseek-ai/a')], {'link': '<' + next_url + '>; rel="next"'})
        second = response([hf_model('deepseek-ai/b')])
        state, fetch = self.run_refresh(first, second, sources=(HF,))
        self.assertEqual(fetch.call_count, 2)
        before = state['sources'][HF['id']]['inventory']
        self.assertEqual(len(before), 2)
        failed, _ = self.run_refresh(first, OSError('page two failed'), sources=(HF,), minutes=15)
        self.assertEqual(failed['sources'][HF['id']]['inventory'], before)
        self.assertEqual(failed['events'], [])

    def test_repeated_link_fields_keep_paginated_catalog_complete(self):
        self.run_refresh(response([hf_model('org/a'), hf_model('org/b')]), sources=(HF,))
        next_url = HF['url'] + '&cursor=page2'
        next_link = f'<{next_url}>; rel="next"'
        first_link = f'<{HF["url"]}>; rel="first"'
        updated = {**hf_model('org/b'), 'sha': 'revision2'}

        def http_page(items, links=()):
            body = json.dumps(items).encode()
            headers = Message()
            headers['Content-Length'] = str(len(body))
            for name, link in links:
                headers[name] = link
            return addinfourl(io.BytesIO(body), headers, HF['url'], 200)

        pages = [http_page([hf_model('org/a')], [('Link', next_link), ('LINK', first_link)]),
                 http_page([updated])]
        with patch('urllib.request.urlopen', side_effect=pages) as fetch:
            state = refresh_monitor(self.directory, sources=(HF,), now=NOW + timedelta(minutes=15))
        saved = state['sources'][HF['id']]
        self.assertEqual([(event['entity_id'], event['kind']) for event in state['events']],
                         [('org/b', 'changed')])
        self.assertIsNone(saved['error'])
        self.assertEqual(saved['inventory']['org/b']['revision'], 'revision2')
        self.assertEqual([call.args[0].full_url for call in fetch.call_args_list], [HF['url'], next_url])
        evidence = json.loads(gzip.decompress((self.directory / saved['evidence']).read_bytes()))
        self.assertEqual(evidence['responses'][0]['headers']['link'], f'{next_link}, {first_link}')

    def test_relative_continuations_refresh_the_complete_catalog(self):
        self.run_refresh(response([hf_model('org/a'), hf_model('org/b'), hf_model('org/c')]),
                         sources=(HF,))
        first_url = HF['url']
        endpoint, query = first_url.split('?', 1)
        second_query, third_query = query + '&cursor=two', query + '&cursor=three'
        first = response([hf_model('org/a')], {'link': f'<?{second_query}>; rel="next"'})
        second = response([hf_model('org/b')], {'link': f'<models?{third_query}>; rel="next"'})
        revised = {**hf_model('org/c'), 'sha': 'revision2'}
        state, fetch = self.run_refresh(first, second, response([revised]), sources=(HF,), minutes=15)
        saved = state['sources'][HF['id']]
        self.assertIsNone(saved['error'])
        expected_urls = [first_url, endpoint + '?' + second_query, endpoint + '?' + third_query]
        self.assertEqual([call.args[0] for call in fetch.call_args_list], expected_urls)
        self.assertEqual(set(saved['inventory']), {'org/a', 'org/b', 'org/c'})
        self.assertEqual([(e['entity_id'], e['kind']) for e in state['events']], [('org/c', 'changed')])
        evidence = json.loads(gzip.decompress((self.directory / saved['evidence']).read_bytes()))
        self.assertEqual([page['url'] for page in evidence['responses']], expected_urls)

    def test_non_array_huggingface_page_preserves_last_complete_snapshot(self):
        baseline, _ = self.run_refresh(response([hf_model('org/a'), hf_model('org/b')]), sources=(HF,))
        original = baseline['sources'][HF['id']]
        next_url = HF['url'] + '&cursor=page2'
        first = response([hf_model('org/a')], {'link': '<' + next_url + '>; rel="next"'})
        for minutes, pages in [(15, [response({})]), (30, [first, response('')])]:
            with self.subTest(minutes=minutes):
                state, _ = self.run_refresh(*pages, response(feed('news')), sources=(HF, FEED), minutes=minutes)
                saved = state['sources'][HF['id']]
                self.assertIsNotNone(saved['error'])
                for key in ('inventory', 'evidence', 'last_success_at'):
                    self.assertEqual(saved[key], original[key])
                self.assertFalse(any(e['source_id'] == HF['id'] for e in state['events']))
                self.assertIsNone(state['sources'][FEED['id']]['error'])

        recovered, _ = self.run_refresh(first, response([]), sources=(HF,), minutes=45)
        self.assertIsNone(recovered['sources'][HF['id']]['error'])
        self.assertEqual([(e['entity_id'], e['kind']) for e in recovered['events'] if e['source_id'] == HF['id']],
                         [('org/b', 'missing')])

    def test_pagination_cannot_leave_the_source_or_loop(self):
        for url in ['https://other.example/page', HF['url']]:
            with self.subTest(url=url):
                first = response([hf_model('deepseek-ai/a')], {'link': '<' + url + '>; rel="next"'})
                with patch('stealthprint.updates._fetch', return_value=first) as fetch:
                    state = refresh_monitor(self.directory / hashlib.sha256(url.encode()).hexdigest(), sources=(HF,), now=NOW)
                self.assertEqual(fetch.call_count, 1)
                self.assertNotIn('inventory', state['sources'][HF['id']])

    def test_sdk_is_parsed_without_execution_and_ignores_formatting(self):
        def sdk(text):
            return response({'encoding': 'base64', 'content': base64.b64encode(text.encode()).decode(),
                             'name': 'chat_model.py', 'html_url': 'https://github.com/example/model.py'})
        initial = 'from typing import Literal\nChatModel = Literal["model-a"]\nraise RuntimeError("must not execute")\n'
        first, _ = self.run_refresh(sdk(initial), sources=(SDK,))
        self.assertEqual(first['sources'][SDK['id']]['inventory']['model-types']['models'], ['model-a'])
        same, _ = self.run_refresh(sdk(initial.replace(' = ', '=')), sources=(SDK,), minutes=15)
        self.assertEqual(same['events'], [])
        changed, _ = self.run_refresh(sdk(initial + '\n"""model-a is no longer supported"""\n'), sources=(SDK,), minutes=30)
        self.assertEqual(changed['events'][0]['kind'], 'changed')
        self.assertIn('no longer', changed['events'][0]['after']['notes'][0])

    def test_sdk_metadata_literals_are_not_model_candidates(self):
        for source, alias, other_alias in [(SDK, 'ChatModel', 'Model'),
                                           (next(s for s in SOURCES if s['id'] == 'anthropic-sdk'),
                                            'Model', 'ChatModel')]:
            with self.subTest(source=source['id']):
                def refresh(declarations, minutes):
                    text = 'from typing import Literal, Union\nfrom typing_extensions import TypeAlias\n' + declarations
                    return self.run_refresh(response({
                        'encoding': 'base64', 'content': base64.b64encode(text.encode()).decode(),
                        'name': 'model.py', 'html_url': 'https://example.com/model.py',
                    }), sources=(source,), minutes=minutes)[0]

                initial = f'{alias}: TypeAlias = Union[Literal["known"], str]\n'
                baseline = refresh(initial, 0)
                unrelated = (f'{other_alias} = Literal["helper"]\n'
                             'def status(value: Literal["ready"]): pass\n'
                             'class Options:\n    mode: Literal["fast"]\n')
                unchanged = refresh(initial + unrelated, 15)
                self.assertEqual(unchanged['events'], baseline['events'])
                self.assertEqual(unchanged['sources'][source['id']]['evidence'],
                                 baseline['sources'][source['id']]['evidence'])

                changed = refresh(initial.replace('"known"', '"known", "new"') + unrelated, 30)
                self.assertEqual(candidate_ids(changed['events'][-1], 'sdk', changed['events']), ['new'])
                saved = changed['sources'][source['id']]
                self.assertEqual(saved['inventory']['model-types']['models'], ['known', 'new'])

                failed = refresh(unrelated, 45)
                self.assertIn(alias, failed['sources'][source['id']]['error'])
                self.assertEqual(failed['events'], changed['events'])
                for field in ('inventory', 'evidence', 'last_success_at'):
                    self.assertEqual(failed['sources'][source['id']][field], saved[field])
                self.assertEqual(load_state(self.directory), failed)

    def test_raw_evidence_round_trips_and_filename_hash_matches(self):
        state, _ = self.run_refresh(response(catalog('model/a'), {'date': 'today', 'etag': 'v1'}))
        relative = state['sources']['openrouter']['evidence']
        body = gzip.decompress((self.directory / relative).read_bytes())
        self.assertEqual(hashlib.sha256(body).hexdigest(), Path(relative).name.split('.')[0])
        saved = json.loads(body)['responses'][0]
        self.assertEqual(saved['url'], ROUTER['url'])
        self.assertEqual(json.loads(saved['body']), catalog('model/a'))
        self.assertEqual(saved['headers']['etag'], 'v1')

    def test_invalid_source_link_does_not_enter_published_data(self):
        bad = feed('unsafe')
        bad['items'][0]['url'] = 'javascript:alert(1)'
        state, _ = self.run_refresh(response(bad), sources=(FEED,))
        self.assertEqual(state['events'], [])
        self.assertIn('HTTP(S)', state['sources'][FEED['id']]['error'])

    def test_history_grouping_keeps_release_and_leak(self):
        old, new = feed('leak')['items'][0], feed('release', kind='release')['items'][0]
        new['date_published'] = '2026-10-17T08:00:00Z'
        snapshot = {'catalog': {'pages': []}, 'feed': {'items': [old, new]}}
        self.assertEqual(group_updates(snapshot)[0]['events'], [new, old])
        self.assertEqual(snapshot['feed']['items'], [old, new])


if __name__ == '__main__':
    unittest.main()
