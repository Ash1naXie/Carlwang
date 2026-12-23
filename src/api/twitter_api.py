"""
Twitter API 客户端
用于从TwexAPI获取Twitter List数据
"""
import os
import shlex
import requests
import time
import logging
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional, Generator
from datetime import datetime, timedelta
from dateutil import parser as date_parser

from ..utils.config_manager import config


class TwitterAPIClient:
    """Twitter API客户端"""
    
    def __init__(self):
        """初始化API客户端"""
        self.api_config = config.get_api_config()
        self.base_url = 'https://api.twexapi.io'
        self.headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        self.default_params = self.api_config.get('default_params', {})
        self.pagination_config = self.api_config.get('pagination', {})
        self.timeout = self.api_config.get('timeout', 30)
        self.retry_attempts = self.api_config.get('retry_attempts', 3)
        self.retry_delay = self.api_config.get('retry_delay', 5)
        # 同一客户端会被多个 List 的线程共用，按 API key 统一控制请求节奏。
        self.min_request_interval = max(0, float(self.api_config.get('min_request_interval_seconds', 5)))
        self._request_lock = threading.Lock()
        self._next_request_at = 0.0
        
        self.session = requests.Session()
        self.session.headers.update(self.headers)
        
        self.logger = logging.getLogger(__name__)
        
        # 请求统计
        self.request_count = 0
        self.error_count = 0
        self.last_request_time = 0
        self.last_request_success = False
    
    def _make_request(self, url: str, params: Dict[str, Any] = None) -> Optional[Dict[str, Any]]:
        """
        发起HTTP请求，包含重试机制
        
        Args:
            url: 请求URL
            params: 请求参数
            
        Returns:
            响应数据或None
        """
        if params is None:
            params = {}
        self.last_request_success = False
        
        api_key = self._get_api_key()
        if not api_key:
            self.logger.error('缺少 TWEXAPI_KEY 环境变量')
            self.error_count += 1
            return None

        # TwexAPI 只接受 list_id 和 next_cursor，不能传旧 API 的 count/list_ids。
        body = {'list_id': str(params['list_id'])}
        if params.get('next_cursor'):
            body['next_cursor'] = params['next_cursor']
        
        for attempt in range(self.retry_attempts):
            try:
                with self._request_lock:
                    wait = self._next_request_at - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)

                    self.logger.info(f"发起API请求 (尝试 {attempt + 1}/{self.retry_attempts}): {url}")
                    self.logger.debug('请求 List %s', body['list_id'])
                    try:
                        response = self.session.post(
                            url,
                            json=body,
                            headers={'Authorization': f'Bearer {api_key}'},
                            timeout=self.timeout
                        )
                    finally:
                        self.last_request_time = time.time()
                        self.request_count += 1
                        self._next_request_at = time.monotonic() + self.min_request_interval

                    if response.status_code == 429:
                        delay = self._retry_after_seconds(response, attempt)
                        self._next_request_at = max(self._next_request_at, time.monotonic() + delay)
                
                # 检查响应状态
                if response.status_code == 200:
                    data = response.json()
                    if not isinstance(data, dict) or data.get('code') not in (0, 200):
                        self.logger.error('TwexAPI 响应格式或业务状态异常')
                        self.error_count += 1
                        return None
                    self.last_request_success = True
                    self.logger.info(f"API请求成功: {url}")
                    return data
                
                elif response.status_code == 429:
                    if attempt < self.retry_attempts - 1:
                        self.logger.warning('API 速率限制 (429)，同一游标将在 %.1f 秒后重试', delay)
                    continue
                
                elif response.status_code in [500, 502, 503, 504]:
                    # 服务器错误，可重试
                    if attempt < self.retry_attempts - 1:
                        delay = self.retry_delay * (attempt + 1)
                        self.logger.warning(f"服务器错误 ({response.status_code})，等待 {delay} 秒后重试")
                        time.sleep(delay)
                    continue
                
                else:
                    # 其他错误
                    self.logger.error(f"API请求失败: HTTP {response.status_code}")
                    self.error_count += 1
                    return None
                
            except requests.exceptions.Timeout:
                self.logger.warning(f"请求超时，尝试 {attempt + 1}/{self.retry_attempts}")
                if attempt < self.retry_attempts - 1:
                    time.sleep(self.retry_delay * (attempt + 1))
                    continue
                else:
                    self.logger.error("请求超时，已达到最大重试次数")
                    self.error_count += 1
                    return None
            
            except requests.exceptions.RequestException as e:
                self.logger.error(f"请求异常: {e}")
                if attempt < self.retry_attempts - 1:
                    time.sleep(self.retry_delay * (attempt + 1))
                    continue
                else:
                    self.logger.error("网络异常，已达到最大重试次数")
                    self.error_count += 1
                    return None
            
            except Exception as e:
                self.logger.error(f"未知错误: {e}")
                self.error_count += 1
                return None
        
        self.error_count += 1
        return None

    def _retry_after_seconds(self, response, attempt: int) -> float:
        """优先遵守服务端给出的等待时间，否则按 5/15/45 秒退避。"""
        value = response.headers.get('Retry-After') if response.headers else None
        if value is None:
            try:
                payload = response.json()
                value = payload.get('retry_after') if isinstance(payload, dict) else None
            except (ValueError, requests.exceptions.RequestException):
                pass
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return min(300.0, float(self.retry_delay) * (3 ** attempt))

    @staticmethod
    def _get_api_key() -> Optional[str]:
        key = os.environ.get('TWEXAPI_KEY')
        if key:
            return key
        env_file = Path(__file__).resolve().parents[2] / '.env'
        if not env_file.exists():
            return None
        for line in env_file.read_text(encoding='utf-8').splitlines():
            if line.startswith('TWEXAPI_KEY='):
                try:
                    values = shlex.split(line.partition('=')[2], comments=True)
                    return values[0] if values else None
                except ValueError:
                    return None
        return None
    
    def fetch_tweets(self, list_id: str = None, **kwargs) -> tuple[List[Dict[str, Any]], Optional[str]]:
        """
        获取推文列表（单页），返回推文列表和下一页游标
        
        Args:
            list_id: 列表ID，如果不指定则使用默认值
            **kwargs: 其他请求参数
            
        Returns:
            (推文数据列表, next_cursor)
        """
        endpoint = '/twitter/list/tweets/page'
        # 确保URL正确构建
        base_url = self.base_url.rstrip('/')
        endpoint = endpoint.lstrip('/')
        url = f"{base_url}/{endpoint}"
        
        list_id = list_id or self.default_params.get('list_id')
        if not list_id:
            list_ids = self.default_params.get('list_ids') or []
            list_id = list_ids[0] if list_ids else None
        if not list_id:
            self.logger.error('缺少 Twitter List ID')
            return [], None

        params = {'list_id': list_id}
        if kwargs.get('cursor'):
            params['next_cursor'] = kwargs['cursor']
        
        response_data = self._make_request(url, params)
        
        if response_data:
            if isinstance(response_data, dict):
                tweets = response_data.get('data', [])
                if not isinstance(tweets, list):
                    self.logger.error('TwexAPI data 不是推文数组')
                    return [], None
                next_cursor = response_data.get('next_cursor') if response_data.get('has_next_page') else None
                normalized = [self._normalize_tweet(tweet) for tweet in tweets if isinstance(tweet, dict)]
                normalized = [tweet for tweet in normalized if tweet]
                self.logger.info('成功获取 %s 条推文', len(normalized))
                return normalized, next_cursor
        
        return [], None

    @staticmethod
    def _normalize_user(user: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(user, dict):
            return {}
        normalized = dict(user)
        normalized['id_str'] = str(user.get('id_str') or user.get('id') or '')
        normalized['avatar'] = user.get('profile_image_url')
        normalized['friends_count'] = user.get('following_count') or 0
        return normalized

    @classmethod
    def _normalize_tweet(cls, tweet: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tweet_id = tweet.get('tweet_id') or tweet.get('id') or tweet.get('id_str')
        if not tweet_id:
            return None
        normalized = dict(tweet)
        normalized['id_str'] = str(tweet_id)
        normalized['full_text'] = tweet.get('full_text') or tweet.get('text') or ''
        normalized['conversation_id_str'] = tweet.get('conversation_id')
        normalized['in_reply_to_status_id_str'] = tweet.get('in_reply_to')
        normalized['user'] = cls._normalize_user(tweet.get('user'))
        try:
            normalized['view_count'] = int(tweet.get('view_count') or 0)
        except (TypeError, ValueError):
            normalized['view_count'] = 0
        for source, target in (('quote', 'quoted_status'), ('retweeted_tweet', 'retweeted_status')):
            nested = tweet.get(source)
            if isinstance(nested, dict) and nested:
                normalized[target] = cls._normalize_tweet(nested)
        media = tweet.get('media') or []
        normalized['entities'] = [
            {'type': item.get('type'), 'link': item.get('media_url') or item.get('expanded_url')}
            for item in media if isinstance(item, dict)
        ]
        return normalized
    
    def fetch_tweets_with_pagination(self, list_id: str = None, 
                                   max_pages: int = None, 
                                   page_size: int = None,
                                   hours_limit: int = 2) -> Generator[List[Dict[str, Any]], None, None]:
        """
        获取推文列表（支持分页和时间过滤）
        使用 next_cursor 机制进行真正的分页
        
        Args:
            list_id: 列表ID
            max_pages: 最大页数（默认100页，从配置读取）
            page_size: 每页大小（建议值，实际由API返回决定）
            hours_limit: 时间限制（小时），只拉取过去N小时的推文，默认2小时
            
        Yields:
            每页的推文数据列表
        """
        # 设置最大页数（从配置读取，默认100页作为保护机制）
        config_max_pages = self.pagination_config.get('max_pages', 100)
        if max_pages is None:
            max_pages = config_max_pages
        else:
            # 允许通过参数覆盖，但不超过配置的最大值
            max_pages = min(max_pages, config_max_pages)
        
        # 记录实际使用的最大页数
        self.logger.info(f"最大页数限制: {max_pages}页（配置值: {config_max_pages}页）")
            
        # TwexAPI List 接口不接受 count；每页实际数量由服务端决定。
        
        # 计算时间截止点（过去8小时）
        time_cutoff = datetime.now() - timedelta(hours=hours_limit)
        self.logger.info(f"时间过滤: 只拉取 {time_cutoff.strftime('%Y-%m-%d %H:%M:%S')} 之后的推文（使用cursor分页）")
        
        page = 1
        total_tweets = 0
        filtered_tweets = 0
        stopped_by_time = False
        cursor = None  # 使用cursor进行分页
        
        # 跨页跟踪每个项目/账号的最新推文时间（提升到循环外，避免跨页状态丢失）
        project_latest_times = {}  # {user_id: latest_tweet_time} - 跨页累积
        project_ever_had_valid_tweets = {}  # {user_id: bool} - 跨页累积，记录是否曾经有过有效推文
        
        # 早期停止检测：连续空页面计数
        consecutive_empty_pages = 0  # 连续没有有效推文的页面数
        max_consecutive_empty_pages = 5  # 最多允许5页连续空页面
        
        # 早期停止检测：总体效率跟踪
        total_valid_tweets_last_n_pages = 0  # 最近N页的有效推文总数
        pages_for_efficiency_check = 10  # 检查最近10页的效率
        
        while page <= max_pages:
            self.logger.info(f"获取第 {page} 页数据（最多{max_pages}页保护）" + (f", cursor={cursor[:20]}..." if cursor else ", 首页"))
            
            # 构建分页参数
            params = {}
            if page_size:
                params['count'] = page_size
            
            # 使用cursor进行分页（这是正确的方式）
            if cursor:
                params['cursor'] = cursor
            
            tweets, next_cursor = self.fetch_tweets(list_id=list_id, **params)
            
            if not tweets:
                self.logger.info(f"第 {page} 页没有数据，停止分页")
                break
            
            # 过滤推文：只保留过去hours_limit小时内的，并跟踪每个项目的时间状态
            valid_tweets = []
            old_tweet_count = 0  # 记录超时推文数量
            
            # 本页每个项目是否有有效推文（用于本页判断）
            project_has_valid_tweets_this_page = {}  # {user_id: bool} 本页是否有有效推文
            
            for tweet in tweets:
                try:
                    # 提取用户信息
                    user_info = tweet.get('user', {})
                    user_id = user_info.get('id_str', 'unknown')
                    user_name = user_info.get('name', 'Unknown')
                    
                    # 尝试解析 created_at 字段
                    created_at_str = tweet.get('created_at', '')
                    if created_at_str:
                        # 使用 dateutil 解析各种格式的日期
                        tweet_time = date_parser.parse(created_at_str)
                        # 如果是UTC时间，转换为本地时间进行比较
                        if tweet_time.tzinfo:
                            # 转换为本地时间
                            tweet_time = tweet_time.astimezone().replace(tzinfo=None)
                        # 如果没有时区信息但格式符合UTC标准(+0000结尾)，假设为UTC
                        elif created_at_str.endswith('+0000') or 'GMT' in created_at_str or 'UTC' in created_at_str:
                            from datetime import timezone
                            # 将其视为UTC时间并转换为本地时间
                            tweet_time = tweet_time.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
                        
                        # 更新该项目的最新推文时间（跨页累积）
                        if user_id not in project_latest_times or tweet_time > project_latest_times[user_id]:
                            project_latest_times[user_id] = tweet_time
                        
                        # 检查是否在时间范围内
                        if tweet_time >= time_cutoff:
                            valid_tweets.append(tweet)
                            project_has_valid_tweets_this_page[user_id] = True
                            project_ever_had_valid_tweets[user_id] = True  # 标记该项目曾经有过有效推文
                            self.logger.debug(f"保留推文: {user_name} ({user_id}) {tweet_time}")
                        else:
                            # 推文太旧，记录但继续处理其他推文
                            old_tweet_count += 1
                            filtered_tweets += 1
                            self.logger.debug(f"跳过超时推文: {user_name} ({user_id}) {tweet_time} < {time_cutoff}")
                    else:
                        # 如果没有 created_at 字段，保留该推文
                        valid_tweets.append(tweet)
                        project_has_valid_tweets_this_page[user_id] = True
                        project_ever_had_valid_tweets[user_id] = True  # 标记该项目曾经有过有效推文
                        self.logger.warning(f"推文缺少 created_at 字段，已保留: {tweet.get('id_str', 'unknown')}")
                        
                except Exception as e:
                    # 解析失败，保留该推文
                    self.logger.warning(f"解析推文时间失败，已保留: {e}")
                    valid_tweets.append(tweet)
            
            # 智能停止判断：检查是否所有项目都已经超时（使用跨页累积的状态）
            should_stop_by_projects = self._should_stop_by_project_times(
                project_latest_times, 
                project_has_valid_tweets_this_page,  # 本页是否有有效推文
                project_ever_had_valid_tweets,  # 跨页累积：是否曾经有过有效推文
                time_cutoff, 
                hours_limit
            )
            
            # 如果基于项目时间分析应该停止，则设置停止标志
            if should_stop_by_projects:
                stopped_by_time = True
            
            total_tweets += len(valid_tweets)
            self.logger.info(f"第 {page} 页获取到 {len(tweets)} 条推文，过滤后 {len(valid_tweets)} 条，累计 {total_tweets} 条有效推文")
            
            # 早期停止检测1: 连续空页面检测
            if len(valid_tweets) == 0:
                consecutive_empty_pages += 1
                self.logger.debug(f"连续空页面计数: {consecutive_empty_pages}/{max_consecutive_empty_pages}")
                if consecutive_empty_pages >= max_consecutive_empty_pages:
                    self.logger.info(f"连续 {consecutive_empty_pages} 页无有效推文，停止拉取以节省资源")
                    stopped_by_time = True
            else:
                consecutive_empty_pages = 0  # 重置连续空页面计数
            
            # 早期停止检测2: 效率检测（在一定页数后开始检测）
            if page >= pages_for_efficiency_check:
                # 计算最近N页的有效推文密度
                total_valid_tweets_last_n_pages += len(valid_tweets)
                if page > pages_for_efficiency_check:
                    # 滑动窗口：减去N页前的数据（这里简化处理）
                    avg_valid_per_page = total_valid_tweets_last_n_pages / pages_for_efficiency_check
                    if avg_valid_per_page < 1.0:  # 平均每页不到1条有效推文
                        self.logger.info(f"最近 {pages_for_efficiency_check} 页平均有效推文密度过低 ({avg_valid_per_page:.2f}/页)，停止拉取")
                        stopped_by_time = True
                    # 重置计数器（简化的滑动窗口）
                    total_valid_tweets_last_n_pages = len(valid_tweets)
            else:
                total_valid_tweets_last_n_pages += len(valid_tweets)
            
            # 早期停止检测3: 大页数保护（40页以上时更严格）
            if page >= 40:
                active_projects_count = len([uid for uid, has_valid in project_has_valid_tweets_this_page.items() if has_valid])
                if active_projects_count == 0:
                    self.logger.info(f"已拉取 {page} 页，本页无任何活跃项目，停止拉取")
                    stopped_by_time = True
            
            if valid_tweets:
                yield valid_tweets
            
            # 如果因为时间过滤停止，直接退出
            if stopped_by_time:
                self.logger.info(f"已到达时间边界（{hours_limit}小时前），停止拉取")
                break
            
            # 如果没有 next_cursor，说明已经到最后一页
            if not next_cursor:
                self.logger.info("API返回无更多数据（无next_cursor），停止分页")
                break
            
            # 更新cursor为下一页
            cursor = next_cursor
            page += 1
            
            # 请求间隔由共享节流器控制，多个 List 也使用同一节奏。
        
        if page > max_pages:
            self.logger.warning(
                f"达到最大页数限制（{max_pages}页），已获取 {total_tweets} 条推文，可能还有更多数据未拉取"
            )
        
        self.logger.info(f"分页获取完成，总共获取 {total_tweets} 条有效推文（过滤 {filtered_tweets} 条），共 {page-1} 页")
    
    def fetch_all_tweets(self, list_id: str = None, 
                        max_pages: int = None, 
                        page_size: int = None,
                        hours_limit: int = 2) -> List[Dict[str, Any]]:
        """
        获取所有推文（自动处理分页，最多15页，只拉取过去2小时）
        
        Args:
            list_id: 列表ID
            max_pages: 最大页数（从配置读取，默认100页）
            page_size: 每页大小
            hours_limit: 时间限制（小时），默认12小时
            
        Returns:
            所有推文数据列表
        """
        all_tweets = []
        
        try:
            for page_tweets in self.fetch_tweets_with_pagination(
                list_id=list_id, 
                max_pages=max_pages, 
                page_size=page_size,
                hours_limit=hours_limit
            ):
                all_tweets.extend(page_tweets)
                
                # 可以在这里添加进度回调
                self.logger.debug(f"当前已收集 {len(all_tweets)} 条推文")
            
        except Exception as e:
            self.logger.error(f"获取推文数据时发生错误: {e}")
        
        return all_tweets
    
    def get_request_stats(self) -> Dict[str, int]:
        """
        获取请求统计信息
        
        Returns:
            统计信息字典
        """
        return {
            'total_requests': self.request_count,
            'error_count': self.error_count,
            'success_rate': (self.request_count - self.error_count) / max(self.request_count, 1) * 100
        }
    
    def reset_stats(self):
        """重置统计信息"""
        self.request_count = 0
        self.error_count = 0
    
    def close(self):
        """关闭会话"""
        if self.session:
            self.session.close()
    
    def _should_stop_by_project_times(self, 
                                     project_latest_times: Dict[str, datetime], 
                                     project_has_valid_tweets: Dict[str, bool],
                                     project_ever_had_valid_tweets: Dict[str, bool],
                                     time_cutoff: datetime, 
                                     hours_limit: int) -> bool:
        """
        基于项目级别的时间分析判断是否应该停止拉取
        
        Args:
            project_latest_times: 每个项目的最新推文时间 {user_id: latest_time}（跨页累积）
            project_has_valid_tweets: 每个项目本页是否有有效推文 {user_id: bool}
            project_ever_had_valid_tweets: 每个项目是否曾经有过有效推文 {user_id: bool}（跨页累积）
            time_cutoff: 时间截止点
            hours_limit: 时间限制（小时）
            
        Returns:
            是否应该停止拉取
        """
        try:
            if not project_latest_times:
                self.logger.debug("没有项目时间数据，不基于项目时间停止")
                return False
            
            # 计算有多少个项目的最新推文已经超时
            total_projects = len(project_latest_times)
            overdue_projects = 0
            active_projects_with_valid_tweets = 0  # 本页有有效推文的活跃项目数
            projects_ever_had_valid = 0  # 曾经有过有效推文的项目数（跨页累积）
            
            project_analysis = []
            
            for user_id, latest_time in project_latest_times.items():
                is_overdue = latest_time < time_cutoff
                has_valid_tweets_this_page = project_has_valid_tweets.get(user_id, False)
                ever_had_valid = project_ever_had_valid_tweets.get(user_id, False)
                
                if is_overdue:
                    overdue_projects += 1
                    
                if has_valid_tweets_this_page:
                    active_projects_with_valid_tweets += 1
                
                if ever_had_valid:
                    projects_ever_had_valid += 1
                
                project_analysis.append({
                    'user_id': user_id,
                    'latest_time': latest_time,
                    'is_overdue': is_overdue,
                    'has_valid_tweets': has_valid_tweets_this_page,
                    'time_diff_hours': (datetime.now() - latest_time).total_seconds() / 3600
                })
            
            # 记录详细的项目分析
            self.logger.debug(f"项目时间分析: 总项目数={total_projects}, 超时项目数={overdue_projects}, "
                            f"本页有效推文项目数={active_projects_with_valid_tweets}, "
                            f"曾经有有效推文项目数={projects_ever_had_valid}")
            for analysis in project_analysis[:5]:  # 只显示前5个项目的详情
                self.logger.debug(f"  项目 {analysis['user_id']}: 最新推文={analysis['latest_time']}, "
                                f"超时={analysis['is_overdue']}, 有效推文={analysis['has_valid_tweets']}, "
                                f"时间差={analysis['time_diff_hours']:.1f}小时")
            
            # 停止条件1: 如果所有项目的最新推文都已经超时，则停止
            if overdue_projects == total_projects:
                self.logger.info(f"所有 {total_projects} 个项目的最新推文都已超过 {hours_limit} 小时限制，停止拉取")
                return True
            
            # 停止条件2: 如果本页没有任何项目产生有效推文，且大部分项目都已超时（降低阈值）
            # 改进：更积极的停止条件，避免资源浪费
            if active_projects_with_valid_tweets == 0 and overdue_projects >= total_projects * 0.6:  # 从0.7降低到0.6
                self.logger.info(f"本页无任何项目产生有效推文，且 {overdue_projects}/{total_projects} ({overdue_projects/total_projects:.1%}) 项目已超时，停止拉取")
                return True
            
            # 停止条件3: 如果超时项目比例很高（>=80%），且活跃项目很少（更积极）
            overdue_ratio = overdue_projects / total_projects
            if overdue_ratio >= 0.8 and active_projects_with_valid_tweets <= 2:  # 从0.9降低到0.8，活跃项目从1增加到2
                self.logger.info(f"超时项目比例过高 ({overdue_ratio:.1%})，且活跃项目数量过少 ({active_projects_with_valid_tweets})，停止拉取")
                return True
            
            # 停止条件4: 新增连续无效页面保护（基于项目维度）
            # 如果所有曾经有有效推文的项目都已经超时很久，也停止
            if projects_ever_had_valid > 0:
                very_overdue_projects = sum(
                    1 for user_id, latest_time in project_latest_times.items()
                    if latest_time < time_cutoff - timedelta(hours=hours_limit * 2)  # 超时时间的2倍
                    and project_ever_had_valid_tweets.get(user_id, False)
                )
                if very_overdue_projects >= projects_ever_had_valid * 0.8:  # 80%的有效项目都超时很久
                    self.logger.info(f"大部分有效项目 ({very_overdue_projects}/{projects_ever_had_valid}) 都已超时很久，停止拉取")
                    return True
            
            self.logger.debug(f"继续拉取: 超时比例={overdue_ratio:.1%}, 活跃项目数={active_projects_with_valid_tweets}, "
                            f"曾经有有效推文项目数={projects_ever_had_valid}")
            return False
            
        except Exception as e:
            self.logger.error(f"项目时间分析失败: {e}")
            # 发生异常时，保守地继续拉取
            return False


# 全局API客户端实例
twitter_api = TwitterAPIClient()
