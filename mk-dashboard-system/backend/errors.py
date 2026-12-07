class ApiError(Exception):
    """可以直接回給使用者看的錯誤：status 是 HTTP 狀態碼，message 是白話說明。"""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


class ConflictError(ApiError):
    """儲存時發現資料已經被別人改過（或刪掉）。conflicts 列出每一筆衝突，讓畫面請使用者決定。"""

    def __init__(self, conflicts: list[dict]):
        super().__init__("有人在你之後修改了這些資料，請決定要怎麼處理", 409)
        self.conflicts = conflicts
