"""Testes da issue #16 — Fontes das respostas e avaliação (US05, US16, US23).

Cobre os critérios de aceitação:
- fontes visíveis na mensagem de resposta (US16);
- avaliação registrada e atualizada sem duplicar, consultável no admin (US23);
- RN05: só o dono da conversa avalia as mensagens;
- aplicação via HTMX sem recarregar a página.
"""

from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.template.loader import render_to_string
from django.urls import reverse

from apps.accounts.models import User
from apps.conversations.models import Conversation, Message
from apps.feedback.models import Feedback
from apps.knowledge.models import Chunk, Document
from apps.rag.generator import GenerationResult
from apps.rag.models import Retrieval


class BaseAvaliacaoTestCase(TestCase):
    """Base com usuários, conversa e mensagem de resposta com uma fonte."""

    def setUp(self):
        self.cliente = User.objects.create_user(
            username="cliente",
            name="Cliente",
            email="cliente@nexus.test",
            password="senha-forte-123",
            role=User.Role.CLIENTE,
        )
        self.outro = User.objects.create_user(
            username="outro",
            name="Outro Cliente",
            email="outro@nexus.test",
            password="senha-forte-123",
            role=User.Role.CLIENTE,
        )
        self.conversa = Conversation.objects.create(user=self.cliente)
        self.resposta = Message.objects.create(
            conversation=self.conversa,
            role=Message.Role.ASSISTANT,
            content="Você pode devolver em até 30 dias. [Fonte 1]",
        )
        self.documento = Document.objects.create(title="Política de devolução")
        self.trecho = Chunk.objects.create(
            document=self.documento,
            content="Devolução permitida em até 30 dias.",
        )
        Retrieval.objects.create(
            message=self.resposta,
            chunk=self.trecho,
            similarity=0.43,
        )
        self.url = reverse("feedback:avaliar", args=[self.resposta.pk])


class PermissaoTests(BaseAvaliacaoTestCase):
    """RN05 — avaliação restrita ao dono da conversa."""

    def test_nao_autenticado_recebe_403(self):
        """Sem sessão: 403 e nada é persistido."""
        resposta = self.client.post(self.url, {"rating": 5})
        self.assertEqual(resposta.status_code, 403)
        self.assertEqual(Feedback.objects.count(), 0)

    def test_mensagem_de_outra_conversa_recebe_404(self):
        """RN05 — usuário logado não avalia mensagem de conversa alheia."""
        self.client.login(username="outro", password="senha-forte-123")

        resposta = self.client.post(self.url, {"rating": 1})
        self.assertEqual(resposta.status_code, 404)
        self.assertEqual(Feedback.objects.count(), 0)

    def test_mensagem_inexistente_recebe_404(self):
        self.client.login(username="cliente", password="senha-forte-123")

        url = reverse("feedback:avaliar", args=[99999])
        resposta = self.client.post(url, {"rating": 5})
        self.assertEqual(resposta.status_code, 404)


class AvaliacaoTests(BaseAvaliacaoTestCase):
    """US05/US23 — persistência, reavaliação e validação da nota."""

    def setUp(self):
        super().setUp()
        self.client.login(username="cliente", password="senha-forte-123")

    def test_avaliacao_e_persistida_na_mensagem(self):
        resposta = self.client.post(
            self.url, {"rating": 4, "comment": "resposta útil"}
        )

        self.assertEqual(resposta.status_code, 200)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.message, self.resposta)
        self.assertEqual(feedback.rating, 4)
        self.assertEqual(feedback.comment, "resposta útil")

    def test_reavaliacao_atualiza_sem_duplicar(self):
        """Reavaliação atualiza o mesmo registro (nada de duplicar no admin)."""
        self.client.post(self.url, {"rating": 2, "comment": ""})
        self.client.post(self.url, {"rating": 5, "comment": "mudei de ideia"})

        self.assertEqual(Feedback.objects.count(), 1)
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.rating, 5)
        self.assertEqual(feedback.comment, "mudei de ideia")

    def test_nota_invalida_e_recusada(self):
        """Fora da faixa 1..5: nenhum registro e erro no formulário."""
        resposta = self.client.post(self.url, {"rating": 9})

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 0)
        self.assertContains(resposta, "Escolha uma nota de 1 a 5.")

    def test_nota_ausente_e_recusada(self):
        resposta = self.client.post(self.url, {"comment": "sem nota"})

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 0)

    def test_comentario_e_opcional(self):
        self.client.post(self.url, {"rating": 3})

        feedback = Feedback.objects.get()
        self.assertEqual(feedback.comment, "")

    def test_requisicao_htmx_devolve_o_parcial(self):
        """HX-Request recebe o formulário parcial (troca sem reload)."""
        resposta = self.client.post(
            self.url, {"rating": 5}, HTTP_HX_REQUEST="true"
        )

        self.assertEqual(resposta.status_code, 200)
        self.assertContains(resposta, "avaliacao")

    def test_parcial_mostra_estado_ja_avaliado(self):
        """Após avaliar, o parcial exibe a nota registrada."""
        resposta = self.client.post(self.url, {"rating": 5})

        self.assertContains(resposta, "Você avaliou esta resposta com nota 5/5")


class ExibicaoFontesTests(BaseAvaliacaoTestCase):
    """US16 — fontes da resposta visíveis no partial da mensagem."""

    @staticmethod
    def render(mensagem, usuario):
        request = RequestFactory().get("/")
        request.user = usuario
        return render_to_string(
            "partials/message.html", {"mensagem": mensagem}, request=request
        )

    def test_fontes_da_resposta_sao_exibidas(self):
        html = self.render(self.resposta, self.cliente)

        self.assertIn("Política de devolução", html)
        self.assertIn("Devolução permitida em até 30 dias.", html)
        self.assertIn("<details", html)
        # pt-br formata com vírgula decimal (floatformat respeita o locale).
        self.assertRegex(html, r"similaridade 0[,.]430")

    def test_formulario_de_avaliacao_aparece_para_o_dono(self):
        html = self.render(self.resposta, self.cliente)

        self.assertIn("Avalie esta resposta", html)
        # Regressão: o formulário precisa ser montado pela template tag
        # (radios da nota e campo de comentário), sem depender do contexto
        # da view que renderiza a mensagem.
        self.assertIn('type="radio"', html)
        self.assertIn("<textarea", html)

    def test_formulario_nao_aparece_para_outra_pessoa(self):
        """RN05 — sem formulário para quem não é dono da conversa."""
        html = self.render(self.resposta, self.outro)

        self.assertNotIn("Avalie esta resposta", html)

    def test_mensagem_do_usuario_nao_exibe_fontes_nem_avaliacao(self):
        """Só respostas do assistente trazem fontes e avaliação."""
        pergunta = Message.objects.create(
            conversation=self.conversa,
            role=Message.Role.USER,
            content="Posso devolver o produto?",
        )

        html = self.render(pergunta, self.cliente)

        self.assertNotIn("<details", html)
        self.assertNotIn("Avalie esta resposta", html)


class FluxoWebCompletoTests(BaseAvaliacaoTestCase):
    """AC — o chat exibe fontes da resposta gerada e permite avaliar.

    Caminho completo: pergunta no chat → pipeline RAG (mockado na borda
    da busca e da LLM, sem rede) → resposta com auditoria RN09 → partial
    com fontes expansíveis e formulário de avaliação.
    """

    def test_pergunta_no_chat_gera_resposta_com_fontes_e_avaliacao(self):
        conversa = Conversation.objects.create(user=self.cliente)
        self.client.login(username="cliente", password="senha-forte-123")
        url = reverse("conversations:message_send", args=[conversa.pk])

        with patch(
            "apps.rag.pipeline.retriever.retrieve",
            return_value=[
                {
                    "content": self.trecho.content,
                    "source": self.documento.title,
                    "score": 0.91,
                    "chunk_id": self.trecho.pk,
                }
            ],
        ), patch(
            "apps.rag.pipeline.generator.generate_answer",
            return_value=GenerationResult(
                text="Você pode devolver em até 30 dias. [Fonte 1]",
                model="modelo-teste",
                latency_ms=1,
                input_tokens=10,
                output_tokens=10,
            ),
        ):
            resposta = self.client.post(
                url,
                {"content": "Qual é a política de devolução?"},
                HTTP_HX_REQUEST="true",
            )

        self.assertEqual(resposta.status_code, 200)

        # RN09: pergunta e resposta persistidas, com fontes auditadas.
        self.assertEqual(
            conversa.messages.filter(role=Message.Role.USER).count(), 1
        )
        assistente = conversa.messages.get(role=Message.Role.ASSISTANT)
        self.assertEqual(assistente.retrievals.count(), 1)

        # US16: fontes visíveis na resposta exibida pelo chat.
        self.assertContains(resposta, "Fontes da resposta")
        self.assertContains(resposta, "Política de devolução")
        self.assertContains(resposta, "Devolução permitida em até 30 dias.")

        # US05: formulário de avaliação logo abaixo da resposta.
        self.assertContains(resposta, "Avalie esta resposta")
