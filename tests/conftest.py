import sys
from pathlib import Path

# Dodaje src/ do ścieżki Pythona, żeby testy mogły importować moduły produkcyjne
sys.path.insert(0, str(Path(__file__).parent.parent / 'src'))
