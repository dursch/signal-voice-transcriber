"""Offline English -> German using Argos Translate. Models download on first use."""
import os
from functools import lru_cache

@lru_cache(maxsize=1)
def german_model():
    # Never use remote translation providers even if the host has Argos configured.
    os.environ["ARGOS_MODEL_PROVIDER"] = "OPENNMT"
    from argostranslate import package, translate
    if not any(p.from_code == "en" and p.to_code == "de" for p in package.get_installed_packages()):
        package.update_package_index()
        candidate = next((p for p in package.get_available_packages()
                          if p.from_code == "en" and p.to_code == "de"), None)
        if candidate is None:
            raise RuntimeError("English-German Argos model unavailable")
        package.install_from_path(candidate.download())
    languages = {language.code: language for language in translate.get_installed_languages()}
    return languages["en"].get_translation(languages["de"])

def english_to_german(text):
    return german_model().translate(text)
