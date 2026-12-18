import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "aftercare.web:create_app",
        factory=True,
        host="127.0.0.1",
        port=int(os.getenv("AFTERCARE_PORT", "8787")),
    )
