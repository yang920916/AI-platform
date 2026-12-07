class ApiError(Exception):
    """可以直接回給使用者看的錯誤：status 是 HTTP 狀態碼，message 是白話說明。"""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status
