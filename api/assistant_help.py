"""Verified application guides, available even when the AI provider is offline."""
import re
import unicodedata


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


GUIDES = {
    'publish': ('/ajouter-materiel/', {
        'pt': ('Cadastrar materiais', 'Entre na sua conta. No site, abra Marketplace e a opção de adicionar material. No Android, abra Marketplace e toque em Publicar artigo. Preencha título, descrição, cidade e estação, tipo de oferta (venda, aluguel, empréstimo ou serviço), categoria, estado e preço. Adicione fotos e toque em Publicar. Confira os campos indicados se o formulário não for aceito.'),
        'fr': ('Publier du matériel', 'Connectez-vous. Sur le site, ouvrez Marketplace puis l’ajout de matériel. Sur Android, ouvrez Marketplace et touchez Publier un article. Renseignez titre, description, ville et station, type d’offre (vente, location, prêt ou service), catégorie, état et prix. Ajoutez des photos puis publiez. Vérifiez les champs signalés si le formulaire est refusé.'),
        'en': ('Publish equipment', 'Sign in. On the website, open Marketplace and add equipment. On Android, open Marketplace and tap Publish article. Enter the title, description, city and resort, offer type (sale, rent, loan or service), category, condition and price. Add photos and publish. Check any highlighted fields if the form is rejected.'),
    }),
    'manage': ('/ski-material-listings/', {
        'pt': ('Gerenciar anúncios', 'No site, entre na conta que publicou o anúncio e abra seu anúncio no Marketplace. Use Modificar anúncio para atualizar os dados e salvar. Para remover, use Excluir anúncio e confirme. Esses controles aparecem apenas para o proprietário. Você também pode abrir este Marketplace pelo link abaixo no Android.'),
        'fr': ('Gérer ses annonces', 'Sur le site, connectez-vous au compte ayant publié l’annonce puis ouvrez votre annonce dans Marketplace. Utilisez Modifier l’annonce pour changer les informations et enregistrer. Pour la retirer, utilisez Supprimer et confirmez. Ces commandes sont réservées au propriétaire. Le lien ci-dessous permet aussi d’ouvrir ce Marketplace depuis Android.'),
        'en': ('Manage listings', 'On the website, sign in with the account that published the listing and open your listing in Marketplace. Use Edit listing to update and save. To remove it, use Delete and confirm. These controls are only available to the owner. You can also open this Marketplace using the link below from Android.'),
    }),
    'account': ('/profile/', {
        'pt': ('Conta e perfil', 'No site, abra Minha conta para entrar ou criar uma conta. Depois, abra Perfil para atualizar seus dados e foto e salve as alterações. No Android, use a opção de entrar na conta. Nunca envie senha ou códigos de acesso neste chat.'),
        'fr': ('Compte et profil', 'Sur le site, ouvrez Mon compte pour vous connecter ou créer un compte. Ouvrez ensuite Profil pour modifier vos informations et votre photo puis enregistrez. Sur Android, utilisez l’option de connexion au compte. Ne partagez jamais votre mot de passe ni vos codes dans ce chat.'),
        'en': ('Account and profile', 'On the website, open My Account to sign in or register. Then open Profile to update your details and photo and save. On Android, use the account sign-in option. Never share passwords or sign-in codes in this chat.'),
    }),
    'overview': ('/ski-material-listings/', {
        'pt': ('Usar o GrenobleSki', 'Posso orientar você a cadastrar materiais, modificar ou excluir anúncios e acessar sua conta. Para planejar uma saída, abra uma estação e consulte neve, temperatura, abertura e webcams. Em Como chegar, informe a origem e escolha o transporte. Pergunte, por exemplo, “Como cadastrar materiais?” ou “Como modificar meu anúncio?”. O chat orienta você, mas a publicação é feita pelo formulário.'),
        'fr': ('Utiliser GrenobleSki', 'Je peux expliquer comment publier du matériel, modifier ou supprimer une annonce et accéder à votre compte. Pour préparer une sortie, ouvrez une station pour consulter neige, température, ouverture et webcams. Dans Comment venir, renseignez le départ et le transport. Demandez par exemple « Comment publier du matériel ? » ou « Comment modifier mon annonce ? ». Le chat vous guide, la publication se fait dans le formulaire.'),
        'en': ('Use GrenobleSki', 'I can explain how to publish equipment, edit or delete listings and access your account. To plan a trip, open a resort for snow, temperature, opening information and webcams. In Getting there, enter your starting point and transport mode. Try “How do I publish equipment?” or “How do I edit my listing?”. The chat provides guidance. Publishing happens in the form.'),
    }),
}


def application_help(question, history, language='fr'):
    text = normalized(question)
    # Detect the language of the current question before falling back to the interface.
    if re.search(r'\b(como|cadastrar|cadastro|materiais|anuncio|aplicacao|minha|excluir|conta)\b', text):
        language = 'pt'
    elif re.search(r'\b(comment|publier|materiel|annonce|compte|utiliser|supprimer)\b', text):
        language = 'fr'
    elif re.search(r'\b(how|publish|equipment|listing|account|use|delete)\b', text):
        language = 'en'
    language = language.split('-')[0]
    if language not in ('pt', 'fr', 'en'):
        language = 'fr'
    action = re.search(r'\b(como|comment|how|cadastrar|cadastro|publicar|publier|publish|ajouter|adicionar|modifier|modificar|edit|editar|excluir|supprimer|delete|utiliser|usar|help|ajuda|aide)\b', text)
    equipment = re.search(r'\b(materiais|material|materiel|equipment|anuncio|annonce|listing|marketplace|artigo|article)\b', text)
    # A short follow-up may refer to a guide already discussed, never to assistant instructions.
    if action and not equipment and len(text) < 70:
        equipment = any(re.search(r'\b(materiais|material|materiel|equipment|anuncio|annonce|listing|marketplace)\b', normalized(item['content'])) for item in history if item['role'] == 'user')
    topic = None
    if action and equipment:
        topic = 'manage' if re.search(r'\b(modifier|modificar|edit|editar|excluir|supprimer|delete|remover)\b', text) else 'publish'
    elif action and re.search(r'\b(conta|compte|account|perfil|profile|register|registrar)\b', text):
        topic = 'account'
    elif action and re.search(r'\b(app|aplicacao|application|aplicativo|website|site|grenobleski)\b', text):
        topic = 'overview'
    if not topic:
        return None
    url, translations = GUIDES[topic]
    title, answer = translations[language]
    return {'answer': answer + ' [S1]', 'mode': 'local', 'error_code': '',
            'sources': [{'id': 'S1', 'title': title, 'url': url, 'detail': title}]}
