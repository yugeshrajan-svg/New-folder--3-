import os

# Test windows render in memory without opening desktop windows or dialogs.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
