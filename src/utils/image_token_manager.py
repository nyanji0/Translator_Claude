import re
from typing import Dict

class ImageTokenManager:
    """
    Manages the tokenization and detokenization of Markdown image tags.
    This prevents LLMs from modifying image paths during translation.
    """

    def __init__(self):
        # Maps token (e.g., "[[IMG_TOKEN_0]]") to original tag (e.g., "![alt](path)")
        self.tokens: Dict[str, str] = {}
        # Regex pattern for Markdown image syntax: ![alt](path)
        self.image_pattern = re.compile(r'!\[(?P<alt>.*?)\]\((?P<path>.*?)\)')

    def tokenize(self, text: str) -> str:
        """
        Replaces all Markdown image tags in the text with unique tokens.
        """
        self.tokens = {}  # Reset tokens for a new tokenization session

        def replace_match(match: re.Match) -> str:
            original_tag = match.group(0)
            token = f"[[IMG_TOKEN_{len(self.tokens)}]]"
            self.tokens[token] = original_tag
            return token

        return self.image_pattern.sub(replace_match, text)

    def detokenize(self, text: str) -> str:
        """
        Restores the original Markdown image tags using the stored tokens.
        """
        restored_text = text
        # Iterate through tokens in reverse order to avoid issues if tokens are substrings
        # although with [[IMG_TOKEN_N]] this is unlikely to be an issue.
        sorted_tokens = sorted(self.tokens.keys(), key=lambda x: int(re.search(r'\d+', x).group()), reverse=True)

        for token in sorted_tokens:
            if token in restored_text:
                restored_text = restored_text.replace(token, self.tokens[token])

        return restored_text

    def clear(self):
        """Clears the token mapping."""
        self.tokens = {}

if __name__ == "__main__":
    # Quick Local Test
    manager = ImageTokenManager()
    test_text = "Hello ![image](images/img_1.png) world! ![alt text](path/to/img_2.jpg)"

    print(f"Original: {test_text}")

    tokenized = manager.tokenize(test_text)
    print(f"Tokenized: {tokenized}")

    detokenized = manager.detokenize(tokenized)
    print(f"Detokenized: {detokenized}")

    assert detokenized == test_text, "Detokenization failed to restore original text!"
    print("\nAll tests passed!")
