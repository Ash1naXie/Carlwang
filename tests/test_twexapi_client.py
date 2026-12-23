"""TwexAPI List 接口到现有推文模型的离线回归测试。"""

import os
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


class TwexAPIClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config_path = Path(__file__).resolve().parents[1] / 'config' / 'config.json'
        cls.created_config = not cls.config_path.exists()
        if cls.created_config:
            template = cls.config_path.with_name('config.json.template')
            cls.config_path.write_text(template.read_text())
        try:
            from src.api.twitter_api import TwitterAPIClient
            from src.utils.data_mapper import data_mapper
        except Exception:
            if cls.created_config:
                cls.config_path.unlink()
            raise
        cls.client_class = TwitterAPIClient
        cls.mapper = data_mapper

    @classmethod
    def tearDownClass(cls):
        if cls.created_config:
            cls.config_path.unlink()

    def setUp(self):
        self.client = self.client_class()

    def test_post_cursor_and_model_mapping(self):
        created = datetime.now(timezone.utc).strftime('%a %b %d %H:%M:%S +0000 %Y')
        raw_tweet = {
            'tweet_id': '123', 'text': 'Bitcoin update', 'created_at': created,
            'conversation_id': '120', 'in_reply_to': '121', 'view_count': '42',
            'favorite_count': 3, 'media': [{'type': 'photo', 'media_url': 'https://example.com/p.jpg'}],
            'user': {'id': '9', 'screen_name': 'writer', 'name': 'Writer',
                     'following_count': 7, 'profile_image_url': 'https://example.com/a.jpg'},
        }
        first = Mock(status_code=200)
        first.json.return_value = {'code': 0, 'data': [raw_tweet],
                                   'has_next_page': True, 'next_cursor': 'cursor-2'}
        second = Mock(status_code=200)
        second.json.return_value = {'code': 200, 'data': [],
                                    'has_next_page': False, 'next_cursor': ''}
        self.client.session.post = Mock(side_effect=[first, second])
        with patch.dict(os.environ, {'TWEXAPI_KEY': 'test-key'}), \
             patch('src.api.twitter_api.time.sleep'):
            pages = list(self.client.fetch_tweets_with_pagination('list-1', max_pages=3,
                                                                  page_size=100, hours_limit=3))

        self.assertEqual(len(pages), 1)
        normalized = pages[0][0]
        self.assertEqual(normalized['id_str'], '123')
        self.assertEqual(normalized['user']['id_str'], '9')
        self.assertEqual(normalized['view_count'], 42)
        tweet = self.mapper.map_api_data_to_tweet(normalized)
        user = self.mapper.map_api_data_to_user(normalized['user'])
        self.assertEqual((tweet.id_str, tweet.link_url),
                         ('123', 'https://example.com/p.jpg'))
        self.assertEqual((user.id_str, user.friends_count, user.avatar),
                         ('9', 7, 'https://example.com/a.jpg'))
        calls = self.client.session.post.call_args_list
        self.assertEqual(calls[0].args[0], 'https://api.twexapi.io/twitter/list/tweets/page')
        self.assertEqual(calls[0].kwargs['json'], {'list_id': 'list-1'})
        self.assertEqual(calls[1].kwargs['json'],
                         {'list_id': 'list-1', 'next_cursor': 'cursor-2'})
        self.assertEqual(calls[0].kwargs['headers'], {'Authorization': 'Bearer test-key'})

    def test_missing_key_and_http_failure_are_not_success(self):
        self.client.session.post = Mock()
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(self.client_class, '_get_api_key', return_value=None):
            self.assertEqual(self.client.fetch_tweets('list-1'), ([], None))
        self.client.session.post.assert_not_called()
        self.assertFalse(self.client.last_request_success)

        self.client.session.post.return_value = Mock(status_code=403)
        with patch.dict(os.environ, {'TWEXAPI_KEY': 'test-key'}):
            self.assertEqual(self.client.fetch_tweets('list-1'), ([], None))
        self.assertFalse(self.client.last_request_success)

    def test_key_can_be_read_from_ignored_env_file(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(Path, 'exists', return_value=True), \
             patch.object(Path, 'read_text', return_value="TWEXAPI_KEY='local-test-key'\n"):
            self.assertEqual(self.client._get_api_key(), 'local-test-key')

    def test_rate_limit_exhaustion_counts_as_error(self):
        self.client.retry_attempts = 1
        self.client.session.post = Mock(return_value=Mock(status_code=429))
        with patch.dict(os.environ, {'TWEXAPI_KEY': 'test-key'}), \
             patch('src.api.twitter_api.time.sleep') as sleep:
            self.assertEqual(self.client.fetch_tweets('list-1'), ([], None))
        self.assertEqual(self.client.error_count, 1)
        self.assertFalse(self.client.last_request_success)
        sleep.assert_not_called()

    def test_retry_after_retries_the_same_cursor(self):
        limited = Mock(status_code=429, headers={'Retry-After': '12'})
        success = Mock(status_code=200, headers={})
        success.json.return_value = {'code': 200, 'data': [], 'has_next_page': False}
        self.client.session.post = Mock(side_effect=[limited, success])
        clock = [100.0]

        def sleep(seconds):
            clock[0] += seconds

        with patch.dict(os.environ, {'TWEXAPI_KEY': 'test-key'}), \
             patch('src.api.twitter_api.time.monotonic', side_effect=lambda: clock[0]), \
             patch('src.api.twitter_api.time.sleep', side_effect=sleep) as mocked_sleep:
            self.assertEqual(self.client.fetch_tweets('list-1', cursor='cursor-2'), ([], None))

        self.assertEqual(self.client.session.post.call_count, 2)
        self.assertEqual(self.client.session.post.call_args_list[0].kwargs['json'],
                         self.client.session.post.call_args_list[1].kwargs['json'])
        mocked_sleep.assert_called_once_with(12.0)
        self.assertTrue(self.client.last_request_success)

    def test_different_lists_share_request_interval(self):
        response = Mock(status_code=200, headers={})
        response.json.return_value = {'code': 200, 'data': [], 'has_next_page': False}
        self.client.session.post = Mock(return_value=response)
        clock = [100.0]

        def sleep(seconds):
            clock[0] += seconds

        with patch.dict(os.environ, {'TWEXAPI_KEY': 'test-key'}), \
             patch('src.api.twitter_api.time.monotonic', side_effect=lambda: clock[0]), \
             patch('src.api.twitter_api.time.sleep', side_effect=sleep) as mocked_sleep:
            self.client.fetch_tweets('list-1')
            self.client.fetch_tweets('list-2')

        mocked_sleep.assert_called_once_with(5.0)
        self.assertEqual(self.client.session.post.call_count, 2)

    def test_quote_and_retweet_fields(self):
        raw = {'tweet_id': '123', 'text': 'quote', 'view_count': 'unavailable',
               'is_quote_status': True,
               'quote': {'tweet_id': '122', 'user': {'id': '8', 'screen_name': 'quoted'}},
               'retweeted_tweet': {'tweet_id': '121'}}
        normalized = self.client._normalize_tweet(raw)
        self.assertEqual(normalized['quoted_status']['id_str'], '122')
        self.assertEqual(normalized['retweeted_status']['id_str'], '121')
        self.assertEqual(normalized['view_count'], 0)

    def test_last_seen_stops_before_known_tweet_and_next_page(self):
        self.client.fetch_tweets = Mock(return_value=(
            [{'id_str': 'new'}, {'id_str': 'seen'}, {'id_str': 'older'}], 'next'))
        pages = list(self.client.fetch_tweets_with_pagination(
            'list-1', max_pages=3, last_seen_tweet_id='seen'))
        self.assertEqual(pages, [[{'id_str': 'new'}]])
        self.client.fetch_tweets.assert_called_once()


if __name__ == '__main__':
    unittest.main()
