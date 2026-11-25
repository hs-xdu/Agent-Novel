STYLE = '''
QMainWindow, QDialog, QScrollArea { background: #fff8ed; color: #44352b; }
QWidget#planningConfig { background: #fffaf2; }
QListWidget { background: white; border: 1px solid #e8d8c3; border-radius: 6px; outline: none; }
QListWidget::item { padding: 10px 8px; border-radius: 4px; }
QListWidget::item:selected { background: #ffedce; color: #87460d; }
QTabBar::tab { padding: 8px 14px; background: #f8efdf; color: #806c58; border: none; }
QTabBar::tab:selected { background: white; color: #a64f0b; border-bottom: 2px solid #b85b10; }
QLabel { color: #594533; background: transparent; }
QLabel#brand { font-size: 23px; font-weight: 700; color: #7c3d0c; }
QLabel#journey { background: #fff0d4; color: #80531e; border-radius: 8px; padding: 10px 16px; }
QLabel#pageTitle { font-size: 23px; font-weight: 600; color: #46301f; }
QLabel#muted { color: #8a735c; font-size: 12px; }
QListWidget#navigation { background: #fff0d4; color: #74491f; border: none; border-radius: 12px; padding: 12px 6px; outline: none; }
QListWidget#navigation::item { padding: 16px 14px; border-radius: 8px; margin: 4px 2px; }
QListWidget#navigation::item:selected { background: #f8cb83; color: #633409; font-weight: 600; }
QListWidget#navigation::item:hover { background: #ffe1ae; }
QFrame#panel, QTabWidget::pane { background: white; border: 1px solid #eee0cc; border-radius: 10px; }
QLineEdit, QPlainTextEdit, QSpinBox, QComboBox { background: white; color: #49382b; border: 1px solid #e8d8c3; border-radius: 6px; padding: 8px; selection-background-color: #ffdca2; selection-color: #633409; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #d67c21; }
QPlainTextEdit { font-size: 14px; padding: 14px; }
QPlainTextEdit[readOnly="true"] { background: #fffaf2; color: #8a735c; }
QPushButton { background: white; color: #68492f; border: 1px solid #e8d8c3; border-radius: 6px; padding: 9px 16px; min-height: 18px; }
QPushButton:hover { background: #fff0d9; border-color: #dba563; }
QPushButton[primary="true"] { background: #b85b10; color: white; border: 1px solid #b85b10; font-weight: 600; }
QPushButton[primary="true"]:hover { background: #a64f0b; }
QPushButton:disabled { color: #a89580; background: #f3ece1; border-color: #eee0cc; }
QGroupBox { border: 1px solid #eee0cc; border-radius: 7px; margin-top: 12px; padding-top: 14px; font-weight: 500; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
QSplitter::handle { background: transparent; width: 14px; height: 14px; }
QStatusBar { background: #f8eddb; color: #8a735c; border-top: 1px solid #eadac4; padding: 5px; }
'''
