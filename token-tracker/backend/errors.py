class ApiError(Exception):
    """可預期的業務錯誤：訊息會直接顯示給使用者，狀態碼對應 HTTP。"""

    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
