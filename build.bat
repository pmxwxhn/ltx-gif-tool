@echo off
rem Build LTX GIF Tool v1.1 (Windows)
rem Requirements: Python 3.12+; pip install pillow tkinterdnd2 pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "LTX-GIF-Tool" --version-file "LTX-GIF-Tool.version.txt" --icon "assets\gif-tool.ico" --add-data "assets\gif-tool.png;." --hidden-import closeup --hidden-import gifgen --hidden-import tkinterdnd2 --hidden-import PIL --hidden-import PIL.Image --hidden-import PIL.ImageFilter --hidden-import PIL.ImageEnhance --hidden-import PIL.ImageDraw --hidden-import PIL.ImageFont --hidden-import PIL.ImageTk gif-tool.py
echo BUILD_DONE
