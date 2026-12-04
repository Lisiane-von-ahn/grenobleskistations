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
        'pt': ('Usar o GrenobleSki', 'Você pode compartilhar trajetos em Covoiturage e publicar fotos em Stories. Posso orientar você a cadastrar materiais, modificar ou excluir anúncios e acessar sua conta. Para planejar uma saída, abra uma estação e consulte neve, temperatura, abertura e webcams. Em Como chegar, informe a origem e escolha o transporte. Pergunte, por exemplo, “Como cadastrar materiais?” ou “Como modificar meu anúncio?”. O chat orienta você, mas a publicação é feita pelo formulário.'),
        'fr': ('Utiliser GrenobleSki', 'Vous pouvez partager un trajet dans Covoiturage et des photos dans Stories. Je peux expliquer comment publier du matériel, modifier ou supprimer une annonce et accéder à votre compte. Pour préparer une sortie, ouvrez une station pour consulter neige, température, ouverture et webcams. Dans Comment venir, renseignez le départ et le transport. Demandez par exemple « Comment publier du matériel ? » ou « Comment modifier mon annonce ? ». Le chat vous guide, la publication se fait dans le formulaire.'),
        'en': ('Use GrenobleSki', 'You can share a ride in Carpooling and photos in Stories. I can explain how to publish equipment, edit or delete listings and access your account. To plan a trip, open a resort for snow, temperature, opening information and webcams. In Getting there, enter your starting point and transport mode. Try “How do I publish equipment?” or “How do I edit my listing?”. The chat provides guidance. Publishing happens in the form.'),
    }),
}

GUIDES.update({
    'carpool': ('/covoiturage/', {
        'pt': ('Carona e saídas em grupo', 'No site, abra Covoiturage para consultar trajetos. Entre na conta para solicitar lugares e acompanhe o pedido em Minhas reservas. A solicitação depende da aprovação do motorista. Para oferecer um trajeto, use a opção de publicar e informe estação, partida, horário e lugares. No Android, abra Saídas de ski, onde também aparecem as caronas. Combine os detalhes pela mensageria. Consulte os anúncios para saber os lugares e horários disponíveis.'),
        'fr': ('Covoiturage et sorties', 'Sur le site, ouvrez Covoiturage pour consulter les trajets. Connectez-vous pour demander des places et suivez votre demande dans Mes réservations. La demande doit être approuvée par le conducteur. Pour proposer un trajet, utilisez Publier et indiquez station, départ, horaire et places. Sur Android, ouvrez Sorties de ski, qui regroupe aussi les covoiturages. Échangez les détails par la messagerie. Consultez les annonces pour les places et horaires disponibles.'),
        'en': ('Carpooling and ski outings', 'On the website, open Carpooling to browse trips. Sign in to request seats and follow the request in My reservations. The driver must approve the request. To offer a ride, use Publish and enter resort, departure, time and seats. On Android, open Ski outings, which also includes carpools. Use messaging to arrange details. Check the listings for available seats and times.'),
    }),
    'stories': ('/ski-stories/', {
        'pt': ('Compartilhar stories', 'Abra Stories no site ou no Android para ver os momentos da comunidade. Entre na conta e use a opção de publicar uma story, adicione uma foto e preencha as informações do formulário. As stories ficam visíveis por 24 horas. Você pode curtir e comentar e usar os convites de amizade. Evite compartilhar informações pessoais na foto.'),
        'fr': ('Partager des stories', 'Ouvrez Stories sur le site ou sur Android pour découvrir les moments de la communauté. Connectez-vous, utilisez la publication de story, ajoutez une photo et complétez le formulaire. Les stories restent visibles pendant 24 heures. Vous pouvez aimer, commenter et utiliser les invitations d’amitié. Évitez les informations personnelles sur la photo.'),
        'en': ('Share stories', 'Open Stories on the website or Android to see moments from the community. Sign in, choose to publish a story, add a photo and complete the form. Stories remain visible for 24 hours. You can like, comment and use friend invitations. Avoid personal information in photos.'),
    }),
})



def application_help(question, history, language='fr'):
    text = normalized(question)
    # Detect the language of the current question before falling back to the interface.
    if re.search(r'\b(como|cadastrar|cadastro|materiais|anuncio|aplicacao|minha|excluir|conta|carona|caronas)\b', text):
        language = 'pt'
    elif re.search(r'\b(comment|publier|materiel|annonce|compte|utiliser|supprimer|covoiturage)\b', text):
        language = 'fr'
    elif re.search(r'\b(how|publish|equipment|listing|account|use|delete)\b', text):
        language = 'en'
    language = language.split('-')[0]
    if language not in ('pt', 'fr', 'en'):
        language = 'fr'
    action = re.search(r'\b(como|comment|how|cadastrar|cadastro|publicar|publier|publish|ajouter|adicionar|modifier|modificar|edit|editar|excluir|supprimer|delete|utiliser|usar|help|ajuda|aide|share|partager|compartilhar)\b', text)
    equipment = re.search(r'\b(materiais|material|materiel|equipment|anuncio|annonce|listing|marketplace|artigo|article)\b', text)
    # A short follow-up may refer to a guide already discussed, never to assistant instructions.
    if action and not equipment and len(text) < 70:
        equipment = any(re.search(r'\b(materiais|material|materiel|equipment|anuncio|annonce|listing|marketplace)\b', normalized(item['content'])) for item in history if item['role'] == 'user')
    topic = None
    if re.search(r'\b(covoiturage|carona|caronas|carpool|carpooling|ride|rides|trajet|trajets)\b', text) and (action or len(text) < 70):
        topic = 'carpool'
    elif re.search(r'\b(story|stories)\b', text) and (action or len(text) < 70):
        topic = 'stories'
    elif action and equipment:
        topic = 'manage' if re.search(r'\b(modifier|modificar|edit|editar|excluir|supprimer|delete|remover)\b', text) else 'publish'
    elif action and re.search(r'\b(conta|compte|account|perfil|profile|register|registrar)\b', text):
        topic = 'account'
    elif action and re.search(r'\b(app|aplicacao|application|aplicativo|website|site|grenobleski)\b', text):
        topic = 'overview'
    if not topic:
        return None
    if topic == 'carpool' and re.search(r'\b(story|stories)\b', text):
        guides = [GUIDES['carpool'], GUIDES['stories']]
        return {'answer': '\n\n'.join(guide[1][language][1] + f' [S{index}]' for index, guide in enumerate(guides, 1)),
                'mode': 'local', 'error_code': '',
                'sources': [{'id': f'S{index}', 'title': guide[1][language][0], 'url': guide[0], 'detail': guide[1][language][0]} for index, guide in enumerate(guides, 1)]}
    url, translations = GUIDES[topic]
    title, answer = translations[language]
    return {'answer': answer + ' [S1]', 'mode': 'local', 'error_code': '',
            'sources': [{'id': 'S1', 'title': title, 'url': url, 'detail': title}]}
