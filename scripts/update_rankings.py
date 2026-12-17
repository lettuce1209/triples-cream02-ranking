# 在 import 區加入：
import http.client

# 將原本 get_json 函式完整替換為以下內容：
class TemporaryAPIError(RuntimeError):
    pass


def get_json(path):
    global _last_request
    url = API + path
    for attempt in range(5):
        with _request_lock:
            wait = MIN_REQUEST_INTERVAL - (time.monotonic() - _last_request)
            if wait > 0:
                time.sleep(wait)
            _last_request = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={
                'Accept': 'application/json',
                'User-Agent': 'tripleS-divine02-ranking/1.0 (fan-made public data viewer)',
            })
            with urllib.request.urlopen(req, timeout=35) as response:
                value = json.load(response)
            if isinstance(value, dict) and isinstance(value.get('data'), dict):
                value = value['data']
            if isinstance(value, dict) and isinstance(value.get('body'), dict):
                value = value['body']
            return value
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError,
                http.client.HTTPException, ConnectionError) as ex:
            retryable = (not isinstance(ex, urllib.error.HTTPError)
                         or ex.code == 429 or 500 <= ex.code <= 599)
            if not retryable:
                raise RuntimeError(f'讀取 {url} 失敗：{ex}') from ex
            if attempt == 4:
                raise TemporaryAPIError(f'讀取 {url} 重試耗盡：{ex}') from ex
            pause = min(3 * (2 ** attempt) + random.uniform(0, 2), 35)
            if isinstance(ex, urllib.error.HTTPError):
                retry_after = ex.headers.get('Retry-After', '') if ex.headers else ''
                if retry_after.isdigit():
                    pause = max(pause, int(retry_after))
            logging.warning('API 暫時失敗，%.1f 秒後重試 %d/5：%s',
                            pause, attempt + 2, ex)
            time.sleep(pause)
    raise AssertionError('unreachable')


# 將原本 holder_pages 函式完整替換為以下內容：
def holder_pages(slug):
    attempts = 5
    api_failures = 0
    for attempt in range(attempts):
        try:
            return holder_pages_once(slug)
        except (ValueError, TemporaryAPIError) as exc:
            if isinstance(exc, TemporaryAPIError):
                api_failures += 1
                if api_failures >= 2:
                    raise
            if attempt == attempts - 1:
                raise
            delay = min(2 ** attempt, 8) + random.uniform(0, 2)
            logging.warning('%s: %s; retry %d/%d in %.1fs',
                            slug, exc, attempt + 2, attempts, delay)
            time.sleep(delay)
